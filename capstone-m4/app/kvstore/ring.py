"""Consistent hashing ring (ADR 0005) and shard membership.

HashRing: positions are 64-bit BLAKE2b hashes. Each shard gets `vnodes` virtual
nodes, labelled "<shard_id>#<i>". A key belongs to the first virtual node
clockwise from the key's own hash. A HashRing never changes after it is built.

ShardRegistry (design.md, "Shard registration"): keeps one immutable snapshot
(ring, shards by id). Adding or removing a shard builds a new snapshot and
replaces the reference in one assignment, so a request routed concurrently sees
either the old or the new membership, never a mix.

M3: a shard is a replica set (ADR 0009, placement ADR 0012). Every replica registers itself with
its shard ID, replica ID, role and URL, and repeats the registration as its
heartbeat. A shard joins the ring when its first replica registers. Changes to
a shard's replica list replace the shard's replica dict in one assignment, so
readers never iterate a dict that is being changed. Heartbeats only refresh
fields of an existing ReplicaInfo and do not touch the ring.
"""
from __future__ import annotations

import bisect
import hashlib
import re
import threading
import time
import itertools
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from .client import parse_base_url
from .httpserver import Conflict, NotFound, Unavailable, ValidationError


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
REPLICA_INDEX = re.compile(r"^(?P<shard>[a-z0-9-]{1,63})-(?P<index>[1-9][0-9]?)$")
ROLES = ("leader", "follower")
STALE_AFTER_HEARTBEATS = 3


def replica_index(shard_id: str, replica_id: str) -> Optional[int]:
    """1 for "shard-a-1" in shard "shard-a"; None if the ID does not belong to the shard."""
    m = REPLICA_INDEX.match(replica_id or "")
    if not m or m.group("shard") != shard_id:
        return None
    return int(m.group("index"))


@dataclass
class ReplicaInfo:
    replica_id: str
    role: str
    url: str
    registered_at: float
    last_seen: float
    tables: Dict[str, int] = field(default_factory=dict)
    status: Dict[str, Any] = field(default_factory=dict)   # the replica's own replication status


@dataclass
class ShardInfo:
    shard_id: str
    registered_at: float
    replicas: Dict[str, ReplicaInfo] = field(default_factory=dict)
    rr: Any = field(default_factory=itertools.count)       # round-robin start of quorum reads
    suspect_until: Dict[str, float] = field(default_factory=dict)

    @property
    def leader(self) -> Optional[ReplicaInfo]:
        for r in self.replicas.values():
            if r.role == "leader":
                return r
        return None

    @property
    def url(self) -> Optional[str]:
        leader = self.leader
        return leader.url if leader else None

    @property
    def tables(self) -> Dict[str, int]:
        leader = self.leader
        return leader.tables if leader else {}


class ShardRegistry:
    def __init__(self, vnodes: int = 128, heartbeat_seconds: float = 5.0, replication_factor: int = 3,
                 skip_after_failure: float = 5.0, clock: Callable[[], float] = time.time) -> None:
        self.vnodes = vnodes
        self.heartbeat_seconds = heartbeat_seconds
        self.replication_factor = replication_factor
        self.skip_after_failure = skip_after_failure
        self._clock = clock
        self._lock = threading.Lock()  # serialises writers; readers use the snapshot
        self._snapshot: Tuple[HashRing, Dict[str, ShardInfo]] = (HashRing([], vnodes, 0), {})

    # ---------- registration ----------
    def register(self, shard_id: Any, url: Any, tables: Any = None, replica_id: Any = None,
                 role: Any = None, status: Any = None) -> Tuple[bool, int]:
        """Returns (created, ring_version); created is True for a replica not
        seen before. Idempotent: a known replica only refreshes its fields."""
        if not isinstance(shard_id, str) or not SHARD_ID.match(shard_id):
            raise ValidationError("shard_id must match [a-z0-9-]{1,63}")
        if replica_id is None and role is None:      # an M2-style shard: one replica, the leader
            replica_id, role = f"{shard_id}-1", "leader"
        if not isinstance(replica_id, str):
            raise ValidationError("replica_id must be a string like shard-a-1")
        index = replica_index(shard_id, replica_id)
        if index is None:
            raise ValidationError(f"replica_id must be <shard_id>-<n>, like {shard_id}-1")
        if index > self.replication_factor:
            raise ValidationError(f"replica {replica_id}: a shard has {self.replication_factor} replicas "
                                  f"({shard_id}-1 to {shard_id}-{self.replication_factor})")
        if role not in ROLES:
            raise ValidationError("role must be leader or follower")
        if not isinstance(url, str):
            raise ValidationError("url must be a string like http://10.20.10.5:8081")
        try:
            parse_base_url(url)
        except ValueError as e:
            raise ValidationError(str(e)) from None
        tables = tables if isinstance(tables, dict) else {}
        status = status if isinstance(status, dict) else {}
        now = self._clock()
        with self._lock:
            ring, shards = self._snapshot
            shard = shards.get(shard_id)
            if shard is not None and role == "leader":
                leader = shard.leader
                if leader is not None and leader.replica_id != replica_id:
                    raise Conflict(f"shard {shard_id} already has leader {leader.replica_id}; "
                                   f"{replica_id} cannot register as a second leader", "LEADER_CONFLICT")
            known = shard.replicas.get(replica_id) if shard is not None else None
            if known is not None:
                known.url = url          # a restarted replica may come back with a new IP
                known.role = role
                known.last_seen = now
                known.tables = tables
                known.status = status
                return False, ring.version
            info = ReplicaInfo(replica_id, role, url, now, now, tables, status)
            if shard is not None:
                replicas = dict(shard.replicas)
                replicas[replica_id] = info
                shard.replicas = replicas
                return True, ring.version
            new_shards = dict(shards)
            new_shards[shard_id] = ShardInfo(shard_id, now, {replica_id: info})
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

    def remove_replica(self, shard_id: str, replica_id: str) -> None:
        """Forget one replica (it re-registers on its next heartbeat if it is
        still running). The shard stays on the ring."""
        with self._lock:
            shard = self._snapshot[1].get(shard_id)
            if shard is None or replica_id not in shard.replicas:
                raise NotFound(f"replica {replica_id} of shard {shard_id} is not registered", "REPLICA_NOT_FOUND")
            shard.replicas = {k: v for k, v in shard.replicas.items() if k != replica_id}

    # ---------- lookups ----------
    def ring(self) -> HashRing:
        return self._snapshot[0]

    def shard(self, shard_id: str) -> ShardInfo:
        info = self._snapshot[1].get(shard_id)
        if info is None:
            raise NotFound(f"shard {shard_id} is not registered", "SHARD_NOT_FOUND")
        return info

    def owner(self, routing_key: bytes) -> ShardInfo:
        ring, shards = self._snapshot
        if not ring:
            raise Unavailable("no shards are registered with the coordinator", "NO_SHARDS")
        return shards[ring.owner(routing_key)]

    def leader_of(self, shard: ShardInfo) -> ReplicaInfo:
        leader = shard.leader
        if leader is None:
            raise Unavailable(f"shard {shard.shard_id} has no registered leader; writes are refused",
                              "NO_LEADER", shard_id=shard.shard_id)
        return leader

    def route(self, routing_key: bytes) -> Dict[str, Any]:
        info = self.owner(routing_key)
        leader = info.leader
        return {"position": str(hash64(routing_key)), "shard_id": info.shard_id,
                "leader": leader.replica_id if leader else None, "url": info.url,
                "replicas": sorted(info.replicas)}

    def shards(self) -> List[ShardInfo]:
        return sorted(self._snapshot[1].values(), key=lambda s: s.shard_id)

    # ---------- replica health and read order ----------
    def state(self, info: Any, now: Optional[float] = None) -> str:
        now = self._clock() if now is None else now
        return "stale" if now - info.last_seen > STALE_AFTER_HEARTBEATS * self.heartbeat_seconds else "up"

    def read_order(self, shard: ShardInfo) -> List[ReplicaInfo]:
        """Replicas to ask, in order. Round-robin start, so with R of N each
        replica is asked in R of every N reads; replicas that failed in the
        last skip_after_failure seconds or missed heartbeats go last."""
        replicas = [shard.replicas[k] for k in sorted(shard.replicas)]
        if not replicas:
            return []
        start = next(shard.rr) % len(replicas)
        rotated = replicas[start:] + replicas[:start]
        now = self._clock()
        good = [r for r in rotated if shard.suspect_until.get(r.replica_id, 0) <= now and self.state(r, now) == "up"]
        bad = [r for r in rotated if r not in good]
        return good + bad

    def mark_failed(self, shard: ShardInfo, replica_id: str) -> None:
        shard.suspect_until[replica_id] = self._clock() + self.skip_after_failure

    def mark_ok(self, shard: ShardInfo, replica_id: str) -> None:
        if replica_id in shard.suspect_until:
            shard.suspect_until.pop(replica_id, None)

    def describe(self) -> List[Dict[str, Any]]:
        now = self._clock()
        out = []
        for s in self.shards():
            leader = s.leader
            replicas = []
            for r in sorted(s.replicas.values(), key=lambda x: x.replica_id):
                replicas.append({
                    "replica_id": r.replica_id, "role": r.role, "url": r.url, "state": self.state(r, now),
                    "registered_at": r.registered_at, "last_seen": r.last_seen,
                    "seconds_since_heartbeat": round(now - r.last_seen, 1),
                    "suspect_for_seconds": round(max(0.0, s.suspect_until.get(r.replica_id, 0) - now), 1),
                    "items": sum(r.tables.values()), "replication": r.status,
                })
            up = sum(1 for r in replicas if r["state"] == "up")
            out.append({
                "shard_id": s.shard_id,
                "leader": leader.replica_id if leader else None,
                "url": s.url,
                "state": "up" if leader is not None and self.state(leader, now) == "up" else "degraded",
                "replicas_up": up,
                "replicas": replicas,
                "tables": s.tables,
            })
        return out
