"""Versioned record store (M3, ADR 0011: versions, tombstones, ordering).

Every change to the store is an *entry* with a version number. On a replica
the version is the entry's position in the shard's replication log (ADR 0011),
set by the leader; in single mode it is a local counter. Entries carry the
result of a write, never the request, so applying one needs no checks:

  {"v": 57, "op": "set",  "t": "users", "pk": "42", "sk": null, "skt": "S", "item": {...}}
  {"v": 58, "op": "del",  "t": "users", "pk": "42", "sk": null}
  {"v": 59, "op": "drop", "t": "users"}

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
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from .httpserver import Conflict, NotFound, ValidationError
from .ring import hash64
from .tables import sort_value


Item = Dict[str, Any]
Entry = Dict[str, Any]

WRITE_OPS = ("put", "update", "delete", "drop_table")
READ_OPS = ("get", "exists", "query", "stats")
MERKLE_BUCKETS = 256  # leaves of the anti-entropy tree (merkle.py); a power of two


class Cell(NamedTuple):
    sort_val: Any
    item: Optional[Item]  # None = tombstone
    version: int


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
        with self._lock:
            cell = self._tables.get(table, {}).get(pk, {}).get(sk)
            if cell is None:
                return None, self._floors.get(table, 0)
            return cell.item, cell.version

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
                    part[sk] = Cell(sv, e["item"], v)
                else:
                    old = part.get(sk)
                    part[sk] = Cell(old.sort_val if old else None, None, v)
                self._index_set(table, pk, sk, v, op == "del")
            else:
                raise ValueError(f"unknown entry op {op!r}")
            self.last_version = v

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
def plan_write(s: Storage, op: str, a: Any) -> Tuple[Entry, Dict[str, Any]]:
    """Validate a write against the current state. Returns (entry without "v",
    answer). Raises NotFound / Conflict / ValidationError, and then nothing is
    written. The caller holds s.lock until the entry is applied."""
    if op not in WRITE_OPS:
        raise NotFound(f"unknown operation '{op}'", "NOT_FOUND")
    if not isinstance(a, dict):
        raise ValidationError("request body must be a JSON object")
    table = _str(a, "table")
    if op == "drop_table":
        return {"op": "drop", "t": table}, {"dropped": s.has_table(table)}
    pk, sk = _str(a, "pk"), _sk(a)
    current, _ = s.lookup(table, pk, sk)
    if op == "put":
        item = {"key": _dict(a, "key"), "attributes": _dict(a, "attributes")}
        skt = _sk_type(a, sk)
        if current is not None and a.get("if_not_exists"):
            raise Conflict("item already exists (If-None-Match: *)", "ITEM_EXISTS")
        return ({"op": "set", "t": table, "pk": pk, "sk": sk, "skt": skt, "item": item},
                {"created": current is None, "item": item})
    if op == "update":
        attrs = _dict(a, "attributes")
        if current is None:
            raise not_found(table)
        merged = dict(current["attributes"])
        merged.update(attrs)
        item = {"key": current["key"], "attributes": merged}
        return ({"op": "set", "t": table, "pk": pk, "sk": sk, "skt": _sk_type(a, sk), "item": item},
                {"item": item})
    # delete
    if current is None:
        raise not_found(table)
    return {"op": "del", "t": table, "pk": pk, "sk": sk}, {"deleted": True}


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
        item, version = s.lookup(table, pk, _sk(a))
        out: Dict[str, Any] = {"found": item is not None, "version": version}
        if op == "get":
            out["item"] = item
        return out
    # query: every cell of the partition, tombstones included, plus the floor
    cells, floor = s.partition(table, pk)
    return {"floor": floor, "entries": [{"sk": sk, "version": c.version, "item": c.item} for sk, c in cells]}


# ---------- the local store (single mode, and the base of a replica) ----------
class Store:
    """Storage plus a write path without replication: plan, give the entry the
    next version, hand it to `persist` (the replication log on a replica,
    nothing in single mode), apply. All under the storage lock."""

    def __init__(self, storage: Optional[Storage] = None,
                 persist: Optional[Callable[[Entry], None]] = None) -> None:
        self.storage = storage or Storage()
        self.persist = persist

    def write(self, op: str, args: Any) -> Tuple[Dict[str, Any], int]:
        s = self.storage
        with s.lock:
            entry, answer = plan_write(s, op, args)
            entry["v"] = s.last_version + 1
            if self.persist is not None:
                self.persist(entry)
            s.apply(entry)
        answer["version"] = entry["v"]
        return answer, entry["v"]

    def read(self, op: str, args: Any) -> Dict[str, Any]:
        return read_op(self.storage, op, args)
