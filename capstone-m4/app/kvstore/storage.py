"""Versioned record store (M3, ADR 0011: versions, tombstones, ordering;
M4, ADR 0017: timestamps and Last-Write-Wins).

Every change to the store is an *entry* with a version number. On a replica
the version is the entry's position in the shard's replication log (ADR 0011),
set by the leader; in single mode it is a local counter. Entries carry the
result of a write, never the request, so applying one needs no checks:

  {"v": 57, "op": "set",  "t": "users", "pk": "42", "sk": null, "skt": "S", "item": {...}, "ts": [1765450000123, 0]}
  {"v": 58, "op": "del",  "t": "users", "pk": "42", "sk": null, "ts": [1765450000124, 0]}
  {"v": 59, "op": "drop", "t": "users", "ts": [1765450000130, 0]}

M4: "ts" is the record's Last-Write-Wins timestamp (ADR 0017), a hybrid
logical clock value [milliseconds, counter] from the leader, or the client's
own timestamp (X-Kv-Timestamp) when the write carries one. plan_write()
refuses to let a write with an older timestamp replace a newer copy: it is
answered as "lost" and never reaches the log. Writes without a client
timestamp always get a timestamp above the stored one. So, for every key,
log order and timestamp order agree, and the version stays the order that
quorum reads merge by. Entries from M3 logs have no "ts" and count as [0, 0].

Deletes stay as tombstones (item None) with their own version, so a quorum
read can tell "deleted at 58" from "value at 57". Dropping a table removes its
records and remembers the version as the table's floor: a key of that table
that a replica does not hold answers with the floor version, so an old copy
on a lagging replica loses against the drop.

Store layout: table -> partition key -> sort key (None without a sort key)
-> Cell(sort value, item or None, version).

Writes go through plan_write(), which validates against the current state
and returns the entry to log plus the answer for the client. The caller
(Store.write) holds the storage lock from planning to applying, so writes to a
store happen one at a time and the log order is the order in which they took
effect.

Reads (read_op) return versioned answers; the coordinator merges R of them
(quorum.py) and picks the newest.
"""
from __future__ import annotations

import hashlib
import threading
import time
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from .httpserver import Conflict, NotFound, ValidationError
from .ring import hash64
from .tables import sort_value


Item = Dict[str, Any]
Entry = Dict[str, Any]

WRITE_OPS = ("put", "update", "delete", "drop_table")
READ_OPS = ("get", "exists", "query", "stats")
MERKLE_BUCKETS = 256  # leaves of the anti-entropy tree (merkle.py); a power of two


Ts = Tuple[int, int]
ZERO_TS: Ts = (0, 0)
MAX_FUTURE_MS = 60_000   # a client timestamp may be at most this far ahead of the leader's clock


class Cell(NamedTuple):
    sort_val: Any
    item: Optional[Item]  # None = tombstone
    version: int
    ts: Ts = ZERO_TS


def entry_ts(e: Entry) -> Ts:
    ts = e.get("ts")
    if isinstance(ts, (list, tuple)) and len(ts) == 2:
        return int(ts[0]), int(ts[1])
    return ZERO_TS


def ts_header(ts: Optional[Ts]) -> str:
    return f"{ts[0]}.{ts[1]}" if ts else "0.0"


class HLC:
    """Hybrid logical clock (ADR 0017): close to the wall clock in
    milliseconds, never goes back. A counter separates values within one
    millisecond and keeps time moving when the wall clock is behind."""

    def __init__(self, wall_ms: Callable[[], int] = lambda: int(time.time() * 1000)) -> None:
        self.wall_ms = wall_ms
        self.l, self.c = 0, 0
        self._lock = threading.Lock()

    def now(self) -> Ts:
        with self._lock:
            pt = self.wall_ms()
            if pt > self.l:
                self.l, self.c = pt, 0
            else:
                self.c += 1
            return self.l, self.c

    def observe(self, ts: Ts) -> None:
        """After this, now() returns something greater than ts."""
        with self._lock:
            if ts > (self.l, self.c):
                self.l, self.c = ts

    def value(self) -> Ts:
        with self._lock:
            return self.l, self.c


def bucket_of(table: str, pk: str, sk: Optional[str]) -> int:
    key = table.encode("utf-8") + b"\x00" + pk.encode("utf-8") + b"\x00" + (sk or "").encode("utf-8")
    return (hash64(key) * MERKLE_BUCKETS) >> 64


def _key_order(k: Tuple[str, str, Optional[str]]) -> Tuple[str, str, str]:
    return k[0], k[1], k[2] or ""


class Storage:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._tables: Dict[str, Dict[str, Dict[Optional[str], Cell]]] = {}
        self._floors: Dict[str, int] = {}          # table -> version of its last drop
        self.last_version = 0
        self.max_ts: Ts = ZERO_TS                  # highest timestamp applied (restores the leader's HLC)
        # Anti-entropy index: bucket -> {(table, pk, sk): (version, deleted)}; leaf hashes cached.
        self._buckets: List[Dict[Tuple[str, str, Optional[str]], Tuple[int, bool]]] = [
            dict() for _ in range(MERKLE_BUCKETS)]
        self._leaf_cache: List[Optional[bytes]] = [None] * MERKLE_BUCKETS

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    # ---------- reading ----------
    def lookup(self, table: str, pk: str, sk: Optional[str]) -> Tuple[Optional[Item], int]:
        """(item or None, version). For a key never written, the version is the
        table's floor (0 if the table was never dropped)."""
        item, version, _ = self.lookup_ts(table, pk, sk)
        return item, version

    def lookup_ts(self, table: str, pk: str, sk: Optional[str]) -> Tuple[Optional[Item], int, Optional[Ts]]:
        """As lookup(), plus the stored timestamp (None for a key never written)."""
        with self._lock:
            cell = self._tables.get(table, {}).get(pk, {}).get(sk)
            if cell is None:
                return None, self._floors.get(table, 0), None
            return cell.item, cell.version, cell.ts

    def partition(self, table: str, pk: str) -> Tuple[List[Tuple[Optional[str], Cell]], int]:
        with self._lock:
            part = self._tables.get(table, {}).get(pk, {})
            return list(part.items()), self._floors.get(table, 0)

    def has_table(self, table: str) -> bool:
        with self._lock:
            return table in self._tables

    def stats(self) -> Dict[str, int]:
        """Live (not deleted) records per table."""
        with self._lock:
            return {t: sum(1 for p in parts.values() for c in p.values() if c.item is not None)
                    for t, parts in self._tables.items()}

    # ---------- applying entries ----------
    def apply(self, e: Entry) -> None:
        """Apply one entry. Entries must arrive in version order."""
        with self._lock:
            v = e["v"]
            if v <= self.last_version:
                raise ValueError(f"entry {v} is not newer than {self.last_version}")
            op, table = e["op"], e["t"]
            ts = entry_ts(e)
            if op == "drop":
                for pk, part in self._tables.pop(table, {}).items():
                    for sk in part:
                        self._index_remove(table, pk, sk)
                self._floors[table] = v
            elif op in ("set", "del"):
                pk, sk = e["pk"], e.get("sk")
                part = self._tables.setdefault(table, {}).setdefault(pk, {})
                if op == "set":
                    sv = sort_value(sk, e.get("skt") or "S") if sk is not None else None
                    part[sk] = Cell(sv, e["item"], v, ts)
                else:
                    old = part.get(sk)
                    part[sk] = Cell(old.sort_val if old else None, None, v, ts)
                self._index_set(table, pk, sk, v, op == "del")
            else:
                raise ValueError(f"unknown entry op {op!r}")
            self.last_version = v
            if ts > self.max_ts:
                self.max_ts = ts

    # ---------- anti-entropy index (merkle.py) ----------
    def _index_set(self, table: str, pk: str, sk: Optional[str], v: int, deleted: bool) -> None:
        b = bucket_of(table, pk, sk)
        self._buckets[b][(table, pk, sk)] = (v, deleted)
        self._leaf_cache[b] = None

    def _index_remove(self, table: str, pk: str, sk: Optional[str]) -> None:
        b = bucket_of(table, pk, sk)
        if self._buckets[b].pop((table, pk, sk), None) is not None:
            self._leaf_cache[b] = None

    def leaf_hashes(self) -> Tuple[List[bytes], Dict[str, int], int]:
        """Hash of every bucket's (key, version, deleted) set, the table floors
        and the last version, all taken under one lock so they belong together.
        Only buckets changed since the last call are hashed again."""
        with self._lock:
            leaves: List[bytes] = []
            for b in range(MERKLE_BUCKETS):
                cached = self._leaf_cache[b]
                if cached is None:
                    h = hashlib.blake2b(digest_size=16)
                    for key in sorted(self._buckets[b], key=_key_order):
                        v, d = self._buckets[b][key]
                        h.update(repr((key[0], key[1], key[2], v, d)).encode("utf-8"))
                    cached = self._leaf_cache[b] = h.digest()
                leaves.append(cached)
            return leaves, dict(self._floors), self.last_version

    def bucket_keys(self, b: int) -> List[Dict[str, Any]]:
        with self._lock:
            return [{"table": k[0], "pk": k[1], "sk": k[2], "version": v, "deleted": d}
                    for k, (v, d) in sorted(self._buckets[b].items(), key=lambda kv: _key_order(kv[0]))]


# ---------- argument helpers ----------
def _str(args: Dict[str, Any], name: str) -> str:
    v = args.get(name)
    if not isinstance(v, str) or not v:
        raise ValidationError(f"'{name}' must be a non-empty string")
    return v


def _sk(args: Dict[str, Any]) -> Optional[str]:
    v = args.get("sk")
    if v is not None and not isinstance(v, str):
        raise ValidationError("'sk' must be a string or null")
    return v


def _dict(args: Dict[str, Any], name: str) -> Dict[str, Any]:
    v = args.get(name)
    if not isinstance(v, dict):
        raise ValidationError(f"'{name}' must be an object")
    return v


def _sk_type(args: Dict[str, Any], sk: Optional[str]) -> str:
    skt = args.get("sk_type") or "S"
    if skt not in ("S", "N"):
        raise ValidationError("'sk_type' must be S or N")
    if sk is not None:
        try:
            sort_value(sk, skt)
        except ArithmeticError:  # decimal.InvalidOperation: sk_type N with a non-number
            raise ValidationError("'sk' is not a number but 'sk_type' is N") from None
    return skt


def project(item: Item, fields: Optional[List[str]]) -> Item:
    if not fields:
        return item
    attrs = item["attributes"]
    return {"key": item["key"], "attributes": {f: attrs[f] for f in fields if f in attrs}}


def not_found(table: str) -> NotFound:
    return NotFound(f"item not found in table {table}", "ITEM_NOT_FOUND")


# ---------- writes ----------
def _client_ts(a: Dict[str, Any], hlc: HLC) -> Optional[Ts]:
    raw = a.get("client_ts")
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValidationError("'client_ts' (X-Kv-Timestamp) must be a non-negative integer of milliseconds")
    limit = hlc.wall_ms() + MAX_FUTURE_MS
    if raw > limit:
        raise ValidationError(f"X-Kv-Timestamp {raw} is more than {MAX_FUTURE_MS // 1000} s ahead of the "
                              f"leader's clock ({limit - MAX_FUTURE_MS})", "TIMESTAMP_IN_FUTURE")
    return raw, 0


def _write_ts(stored: Optional[Ts], client: Optional[Ts], hlc: HLC) -> Optional[Ts]:
    """Timestamp for a write, or None when the write loses under LWW."""
    if client is not None:
        if stored is not None and client <= stored:
            return None                                  # an equal or newer copy is stored: it stays
        hlc.observe(client)
        return client
    ts = hlc.now()
    if stored is not None and ts <= stored:              # stored copy came with a client timestamp ahead of us
        ts = (stored[0], stored[1] + 1)
        hlc.observe(ts)
    return ts


def _lost(current: Optional[Item], version: int, stored: Optional[Ts], client: Ts) -> Tuple[None, Dict[str, Any]]:
    return None, {"conflict": "lost", "item": current, "version": version, "ts": list(stored or ZERO_TS),
                  "client_ts": list(client)}


def plan_write(s: Storage, op: str, a: Any, hlc: Optional[HLC] = None) -> Tuple[Optional[Entry], Dict[str, Any]]:
    """Validate a write against the current state. Returns (entry without "v",
    answer); the entry is None when the write lost under Last-Write-Wins (its
    timestamp is not newer than the stored copy's), and then nothing is
    written. Raises NotFound / Conflict / ValidationError, and then nothing is
    written either. The caller holds s.lock until the entry is applied."""
    if op not in WRITE_OPS:
        raise NotFound(f"unknown operation '{op}'", "NOT_FOUND")
    if not isinstance(a, dict):
        raise ValidationError("request body must be a JSON object")
    hlc = hlc or HLC()
    table = _str(a, "table")
    if op == "drop_table":
        return {"op": "drop", "t": table, "ts": list(hlc.now())}, {"dropped": s.has_table(table)}
    pk, sk = _str(a, "pk"), _sk(a)
    current, version, stored = s.lookup_ts(table, pk, sk)
    client = _client_ts(a, hlc)
    if op == "put":
        item = {"key": _dict(a, "key"), "attributes": _dict(a, "attributes")}
        skt = _sk_type(a, sk)
        if current is not None and a.get("if_not_exists"):
            raise Conflict("item already exists (If-None-Match: *)", "ITEM_EXISTS")
        ts = _write_ts(stored, client, hlc)
        if ts is None:
            return _lost(current, version, stored, client)  # type: ignore[arg-type]
        return ({"op": "set", "t": table, "pk": pk, "sk": sk, "skt": skt, "item": item, "ts": list(ts)},
                {"created": current is None, "item": item, "ts": list(ts)})
    if op == "update":
        attrs = _dict(a, "attributes")
        if current is None:
            raise not_found(table)
        ts = _write_ts(stored, client, hlc)
        if ts is None:
            return _lost(current, version, stored, client)  # type: ignore[arg-type]
        merged = dict(current["attributes"])
        merged.update(attrs)
        item = {"key": current["key"], "attributes": merged}
        return ({"op": "set", "t": table, "pk": pk, "sk": sk, "skt": _sk_type(a, sk), "item": item, "ts": list(ts)},
                {"item": item, "ts": list(ts)})
    # delete
    if current is None:
        raise not_found(table)
    ts = _write_ts(stored, client, hlc)
    if ts is None:
        return _lost(current, version, stored, client)  # type: ignore[arg-type]
    return {"op": "del", "t": table, "pk": pk, "sk": sk, "ts": list(ts)}, {"deleted": True, "ts": list(ts)}


# ---------- reads ----------
def read_op(s: Storage, op: str, a: Any) -> Dict[str, Any]:
    """Versioned answers. A replica never answers 404 for a missing key:
    "not found at version v" is an answer the quorum needs."""
    if op not in READ_OPS:
        raise NotFound(f"unknown operation '{op}'", "NOT_FOUND")
    if not isinstance(a, dict):
        raise ValidationError("request body must be a JSON object")
    if op == "stats":
        tables = s.stats()
        return {"tables": tables, "items": sum(tables.values()), "last_version": s.last_version}
    table = _str(a, "table")
    pk = _str(a, "pk")
    if op in ("get", "exists"):
        item, version, ts = s.lookup_ts(table, pk, _sk(a))
        out: Dict[str, Any] = {"found": item is not None, "version": version, "ts": list(ts) if ts else None}
        if op == "get":
            out["item"] = item
        return out
    # query: every cell of the partition, tombstones included, plus the floor
    cells, floor = s.partition(table, pk)
    return {"floor": floor, "entries": [{"sk": sk, "version": c.version, "ts": list(c.ts), "item": c.item}
                                        for sk, c in cells]}


# ---------- the local store (single mode, and the base of a replica) ----------
class Store:
    """Storage plus a write path without replication: plan, give the entry the
    next version, hand it to `persist` (the replication log on a replica,
    nothing in single mode), apply. All under the storage lock."""

    def __init__(self, storage: Optional[Storage] = None,
                 persist: Optional[Callable[[Entry], None]] = None, hlc: Optional[HLC] = None) -> None:
        self.storage = storage or Storage()
        self.persist = persist
        self.hlc = hlc or HLC()

    def write(self, op: str, args: Any) -> Tuple[Dict[str, Any], int]:
        s = self.storage
        with s.lock:
            entry, answer = plan_write(s, op, args, self.hlc)
            if entry is None:                     # lost under Last-Write-Wins: nothing to store
                return answer, answer["version"]
            entry["v"] = s.last_version + 1
            if self.persist is not None:
                self.persist(entry)
            s.apply(entry)
        answer["version"] = entry["v"]
        return answer, entry["v"]

    def read(self, op: str, args: Any) -> Dict[str, Any]:
        return read_op(self.storage, op, args)
