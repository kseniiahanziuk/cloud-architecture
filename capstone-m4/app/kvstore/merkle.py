"""Anti-entropy: find where replicas differ without walking the log (optional M3 task).

Each replica keeps its keys in 256 buckets by hash (storage.Storage). A bucket's
hash covers every (table, pk, sk, version, deleted) in it, so two replicas
with the same writes applied have equal bucket hashes. The buckets are the
leaves of a binary Merkle tree:

    level 0: root (also covers the table floors, i.e. dropped tables)
    level 1: 2 nodes ... level 8: 256 leaves (buckets)

Comparison (coordinator, diverging_keys): ask both replicas for the root; if
the roots are equal, the replicas hold the same data, after 2 requests. If
not, ask only for the children of nodes that differ, level by level, then
for the keys of the buckets that differ. When few keys differ, the number of
requests grows with the depth of the tree (8 levels), not with the data.

The comparison is a snapshot: a write in flight can be on the leader and not
yet on a follower, so a difference is real only if it remains on a second
check, or when no writes are running.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable, Dict, List, Optional, Tuple

from .storage import MERKLE_BUCKETS, Storage

DEPTH = MERKLE_BUCKETS.bit_length() - 1   # 256 leaves -> 8


def _h(*parts: bytes) -> bytes:
    h = hashlib.blake2b(digest_size=16)
    for p in parts:
        h.update(p)
    return h.digest()


def build(storage: Storage) -> Tuple[List[List[bytes]], int]:
    """All levels of the tree (levels[0] = [root], levels[DEPTH] = leaves) and
    the storage's last version at the time."""
    leaves, floors, last_version = storage.leaf_hashes()
    levels: List[List[bytes]] = [leaves]
    while len(levels[0]) > 1:
        below = levels[0]
        levels.insert(0, [_h(below[i], below[i + 1]) for i in range(0, len(below), 2)])
    floors_bytes = json.dumps(sorted(floors.items())).encode("utf-8")
    levels[0] = [_h(levels[0][0], floors_bytes)]
    return levels, last_version


def node_hashes(storage: Storage, level: int, nodes: Optional[List[int]]) -> Dict[str, Any]:
    """Answer of GET /internal/replication/merkle on a replica."""
    if not 0 <= level <= DEPTH:
        raise ValueError(f"level must be 0 to {DEPTH}")
    levels, last_version = build(storage)
    width = len(levels[level])
    wanted = nodes if nodes is not None else list(range(width))
    bad = [n for n in wanted if not 0 <= n < width]
    if bad:
        raise ValueError(f"nodes out of range for level {level} (0 to {width - 1}): {bad}")
    return {"level": level, "depth": DEPTH, "last_version": last_version,
            "hashes": {str(n): levels[level][n].hex() for n in wanted}}


Fetch = Callable[[int, List[int]], Dict[str, str]]       # (level, nodes) -> {node: hash}
FetchBucket = Callable[[int], List[Dict[str, Any]]]      # bucket -> keys


def diverging_keys(ref: Fetch, other: Fetch, ref_bucket: FetchBucket, other_bucket: FetchBucket,
                   max_keys: int = 50) -> Dict[str, Any]:
    """Walk two trees from the root down, only into nodes that differ."""
    requests = 0
    differing = [0]
    for level in range(0, DEPTH + 1):
        a, b = ref(level, differing), other(level, differing)
        requests += 2
        differing = [n for n in differing if a.get(str(n)) != b.get(str(n))]
        if not differing:
            # Below the root everything matched: only the table floors (drops) differ.
            return {"equal": level == 0, "requests": requests, "differing_buckets": [], "keys": [],
                    "floors_differ": level > 0}
        if level < DEPTH:
            differing = [c for n in differing for c in (2 * n, 2 * n + 1)]
    keys: List[Dict[str, Any]] = []
    for bucket in differing:
        ka = {(k["table"], k["pk"], k["sk"]): k for k in ref_bucket(bucket)}
        kb = {(k["table"], k["pk"], k["sk"]): k for k in other_bucket(bucket)}
        requests += 2
        for key in sorted(set(ka) | set(kb), key=lambda k: (k[0], k[1], k[2] or "")):
            x, y = ka.get(key), kb.get(key)
            if x is None or y is None or (x["version"], x["deleted"]) != (y["version"], y["deleted"]):
                keys.append({"table": key[0], "pk": key[1], "sk": key[2], "bucket": bucket,
                             "reference": None if x is None else {"version": x["version"], "deleted": x["deleted"]},
                             "replica": None if y is None else {"version": y["version"], "deleted": y["deleted"]}})
    return {"equal": False, "requests": requests, "differing_buckets": differing,
            "keys": keys[:max_keys], "keys_total": len(keys)}
