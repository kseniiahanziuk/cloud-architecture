"""Quorum reads on the coordinator (ADR 0009) and merging versioned answers.

A read asks R replicas of the key's shard in parallel and returns the answer
with the highest version. A confirmed write is on W replicas; with
R + W > N the R replicas asked include at least one of them, so the newest
answer among them is at least as new as the latest confirmed write.

Which replicas: ShardRegistry.read_order(), a round-robin start per shard, so
reads are spread over all N replicas (with R = 2 of N = 3 each replica gets
two thirds of the shard's reads). Replicas that failed recently or missed
heartbeats are asked last.

Replacing a replica: if one of the R fails, the next replica in the order is
asked. If after `hedge_delay` fewer than R have answered, the next replica is
asked too (a hedged request), so one slow or dead replica costs about
hedge_delay instead of the client timeout. The first R answers are used.
Fewer than R answers in total: 503 QUORUM_NOT_REACHED, never a guess from
fewer replicas.

M4: the answers carry the record's Last-Write-Wins timestamp too. Merging still
picks the highest version: the leader lets a write into the log only if its
timestamp is newer than the stored copy's (storage.plan_write, ADR 0017), so
for one key the highest version is also the newest timestamp, while a table
drop (a version with no timestamp per key) still hides older copies.
The pool threads get the request's trace ID (obs.with_trace).
"""
from __future__ import annotations

import collections
import threading
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Any, Dict, List, Optional, Tuple

from . import obs
from .client import ShardClient
from .httpserver import KvError, Unavailable
from .ring import ReplicaInfo, ShardInfo, ShardRegistry
from .storage import project
from .tables import sort_value

Answer = Dict[str, Any]


class QuorumReader:
    def __init__(self, client: ShardClient, registry: ShardRegistry, read_quorum: int,
                 hedge_delay: float = 0.05, pool_size: int = 64) -> None:
        self.client = client
        self.registry = registry
        self.r = read_quorum
        self.hedge_delay = hedge_delay
        self._pool = ThreadPoolExecutor(max_workers=pool_size, thread_name_prefix="quorum")
        self._counts_lock = threading.Lock()
        self.asked: Dict[str, int] = collections.Counter()
        self.answered: Dict[str, int] = collections.Counter()
        self.failed: Dict[str, int] = collections.Counter()
        self.hedged = 0

    def _count(self, counter: Dict[str, int], key: str) -> None:
        with self._counts_lock:
            counter[key] += 1

    def read(self, shard: ShardInfo, op: str, args: Dict[str, Any]) -> List[Answer]:
        order = self.registry.read_order(shard)
        if len(order) < self.r:
            raise Unavailable(f"shard {shard.shard_id} has {len(order)} registered replica(s); a read needs "
                              f"{self.r}", "QUORUM_NOT_REACHED", shard_id=shard.shard_id)
        pending: Dict[Future, ReplicaInfo] = {}
        answers: List[Answer] = []
        errors: List[str] = []
        nxt = 0

        call = obs.with_trace(self.client.call, obs.current_trace())

        def launch() -> None:
            nonlocal nxt
            rep = order[nxt]
            nxt += 1
            self._count(self.asked, rep.replica_id)
            pending[self._pool.submit(call, rep.replica_id, rep.url, op, args)] = rep

        for _ in range(self.r):
            launch()
        while len(answers) < self.r and pending:
            more = nxt < len(order)
            done, _ = wait(list(pending), timeout=self.hedge_delay if more else None, return_when=FIRST_COMPLETED)
            if not done:
                self.hedged += 1
                launch()                      # slow: ask one more, keep waiting for all
                continue
            for f in done:
                rep = pending.pop(f)
                try:
                    answers.append(f.result())
                    self._count(self.answered, rep.replica_id)
                    self.registry.mark_ok(shard, rep.replica_id)
                except Unavailable as e:
                    errors.append(f"{rep.replica_id}: {e.message}")
                    self._count(self.failed, rep.replica_id)
                    self.registry.mark_failed(shard, rep.replica_id)
                    if nxt < len(order):
                        launch()
                except KvError:
                    raise                     # 4xx: the request itself is wrong, every replica would say so
        if len(answers) < self.r:
            raise Unavailable(f"only {len(answers)} of the {self.r} replicas a read needs answered for shard "
                              f"{shard.shard_id}: {'; '.join(errors) or 'no answer'}",
                              "QUORUM_NOT_REACHED", shard_id=shard.shard_id)
        return answers[:self.r]

    def describe(self) -> Dict[str, Any]:
        with self._counts_lock:
            return {"read_quorum": self.r, "hedge_delay_ms": int(self.hedge_delay * 1000),
                    "asked": dict(self.asked), "answered": dict(self.answered),
                    "failed": dict(self.failed), "hedged": self.hedged}

    def close(self) -> None:
        self._pool.shutdown(wait=False)


# ---------- merging answers ----------
def newest(answers: List[Answer]) -> Answer:
    """The answer with the highest version. Equal versions are the same log
    entry, so any of them will do."""
    return max(answers, key=lambda a: a.get("version", 0))


def merge_get(answers: List[Answer], fields: Optional[List[str]]) -> Tuple[Optional[Dict[str, Any]], int]:
    item, version, _ = merge_get_ts(answers, fields)
    return item, version


def merge_get_ts(answers: List[Answer], fields: Optional[List[str]]
                 ) -> Tuple[Optional[Dict[str, Any]], int, Optional[List[int]]]:
    best = newest(answers)
    if not best.get("found"):
        return None, best.get("version", 0), best.get("ts")
    return project(best["item"], fields), best["version"], best.get("ts")


def merge_query(answers: List[Answer], sk_type: Optional[str], limit: int) -> List[Dict[str, Any]]:
    """Newest version of every sort key across the answers; drop what is
    older than the newest table floor (a drop) and tombstones; sort; limit."""
    floor = max(a.get("floor", 0) for a in answers)
    best: Dict[Any, Dict[str, Any]] = {}
    for a in answers:
        for e in a.get("entries", []):
            cur = best.get(e["sk"])
            if cur is None or e["version"] > cur["version"]:
                best[e["sk"]] = e
    live = [e for e in best.values() if e["version"] > floor and e.get("item") is not None]
    if sk_type:
        live.sort(key=lambda e: sort_value(e["sk"], sk_type))
    return [e["item"] for e in live[:limit]]
