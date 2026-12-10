"""Consistent hashing ring (ADR 0005) and shard membership.

HashRing: positions are 64-bit BLAKE2b hashes. Each shard gets `vnodes` virtual
nodes, labelled "<shard_id>#<i>". A key belongs to the first virtual node
clockwise from the key's own hash. A HashRing never changes after it is built.

ShardRegistry (design.md, "Shard registration"): keeps one immutable snapshot
(ring, shards by id). Adding or removing a shard builds a new snapshot and
replaces the reference in one assignment, so a request routed concurrently sees
either the old or the new membership, never a mix. Heartbeats only refresh
fields of an existing ShardInfo and do not touch the ring.
"""
from __future__ import annotations

import bisect
import hashlib
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from .client import parse_base_url
from .httpserver import NotFound, Unavailable, ValidationError


HASH_NAME = "blake2b-64"
RING_SIZE = 1 << 64


def hash64(data: bytes) -> int:
    """Stable 64-bit hash, identical in every process and on every machine
    (unlike the built-in hash(), which is randomised per process)."""
    return int.from_bytes(hashlib.blake2b(data, digest_size=8).digest(), "big")


class HashRing:
    def __init__(self, shard_ids: Iterable[str], vnodes: int = 128, version: int = 0) -> None:
        if vnodes < 1:
            raise ValueError("vnodes must be at least 1")
        self.vnodes = vnodes
        self.version = version
        self.shard_ids: Tuple[str, ...] = tuple(sorted(set(shard_ids)))
        # Ties on position are broken by shard id, so every process builds the same ring.
        points = sorted((hash64(f"{s}#{i}".encode("utf-8")), s) for s in self.shard_ids for i in range(vnodes))
        self._positions: List[int] = [p for p, _ in points]
        self._owners: List[str] = [s for _, s in points]

    def __len__(self) -> int:
        return len(self._positions)

    def __bool__(self) -> bool:
        return bool(self._positions)

    def owner_of_hash(self, h: int) -> str:
        if not self._positions:
            raise LookupError("ring is empty")
        i = bisect.bisect_right(self._positions, h)
        return self._owners[0] if i == len(self._positions) else self._owners[i]

    def owner(self, routing_key: bytes) -> str:
        return self.owner_of_hash(hash64(routing_key))

    def ownership(self) -> Dict[str, float]:
        """Share of the ring each shard owns. With uniformly hashed keys this
        is the expected share of keys. owner_of_hash uses bisect_right, so the
        arc [previous, position) belongs to the vnode at `position` (a hash equal
        to a position goes to the next vnode); the arc after the last vnode
        wraps to the first."""
        shares = {s: 0 for s in self.shard_ids}
        if not self._positions:
            return {}
        prev = self._positions[-1] - RING_SIZE
        for p, s in zip(self._positions, self._owners):
            shares[s] += p - prev
            prev = p
        return {s: v / RING_SIZE for s, v in shares.items()}

    def describe(self) -> Dict[str, object]:
        return {
            "ring_version": self.version,
            "hash": HASH_NAME,
            "vnodes": self.vnodes,
            "positions": len(self._positions),
            "ownership": {s: round(v, 4) for s, v in self.ownership().items()},
        }


SHARD_ID = re.compile(r"^[a-z0-9-]{1,63}$")
STALE_AFTER_HEARTBEATS = 3


@dataclass
class ShardInfo:
    shard_id: str
    url: str
    registered_at: float
    last_seen: float
    tables: Dict[str, int] = field(default_factory=dict)


class ShardRegistry:
    def __init__(self, vnodes: int = 128, heartbeat_seconds: float = 5.0,
                 clock: Callable[[], float] = time.time) -> None:
        self.vnodes = vnodes
        self.heartbeat_seconds = heartbeat_seconds
        self._clock = clock
        self._lock = threading.Lock()  # serialises writers; readers use the snapshot
        self._snapshot: Tuple[HashRing, Dict[str, ShardInfo]] = (HashRing([], vnodes, 0), {})

    def register(self, shard_id: Any, url: Any, tables: Any = None) -> Tuple[bool, int]:
        """Returns (created, ring_version). Idempotent: a known id only refreshes."""
        if not isinstance(shard_id, str) or not SHARD_ID.match(shard_id):
            raise ValidationError("shard_id must match [a-z0-9-]{1,63}")
        if not isinstance(url, str):
            raise ValidationError("url must be a string like http://10.20.10.5:8081")
        try:
            parse_base_url(url)
        except ValueError as e:
            raise ValidationError(str(e)) from None
        tables = tables if isinstance(tables, dict) else {}
        now = self._clock()
        with self._lock:
            ring, shards = self._snapshot
            known = shards.get(shard_id)
            if known is not None:
                known.url = url          # a restarted shard may come back with a new IP
                known.last_seen = now
                known.tables = tables
                return False, ring.version
            new_shards = dict(shards)
            new_shards[shard_id] = ShardInfo(shard_id, url, now, now, tables)
            new_ring = HashRing(new_shards.keys(), self.vnodes, ring.version + 1)
            self._snapshot = (new_ring, new_shards)
            return True, new_ring.version

    def remove(self, shard_id: str) -> int:
        with self._lock:
            ring, shards = self._snapshot
            if shard_id not in shards:
                raise NotFound(f"shard {shard_id} is not registered", "SHARD_NOT_FOUND")
            new_shards = {k: v for k, v in shards.items() if k != shard_id}
            new_ring = HashRing(new_shards.keys(), self.vnodes, ring.version + 1)
            self._snapshot = (new_ring, new_shards)
            return new_ring.version

    def ring(self) -> HashRing:
        return self._snapshot[0]

    def owner(self, routing_key: bytes) -> ShardInfo:
        ring, shards = self._snapshot
        if not ring:
            raise Unavailable("no shards are registered with the coordinator", "NO_SHARDS")
        return shards[ring.owner(routing_key)]

    def route(self, routing_key: bytes) -> Dict[str, Any]:
        info = self.owner(routing_key)
        return {"position": str(hash64(routing_key)), "shard_id": info.shard_id, "url": info.url}

    def shards(self) -> List[ShardInfo]:
        return sorted(self._snapshot[1].values(), key=lambda s: s.shard_id)

    def state(self, info: ShardInfo, now: Optional[float] = None) -> str:
        now = self._clock() if now is None else now
        return "stale" if now - info.last_seen > STALE_AFTER_HEARTBEATS * self.heartbeat_seconds else "up"

    def describe(self) -> List[Dict[str, Any]]:
        now = self._clock()
        return [{
            "shard_id": s.shard_id,
            "url": s.url,
            "state": self.state(s, now),
            "registered_at": s.registered_at,
            "last_seen": s.last_seen,
            "seconds_since_heartbeat": round(now - s.last_seen, 1),
            "tables": s.tables,
        } for s in self.shards()]
