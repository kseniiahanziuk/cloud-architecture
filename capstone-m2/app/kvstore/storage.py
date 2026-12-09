"""In-memory record store and the storage operations behind the internal API.

Store layout: table -> canonical partition key -> canonical sort key (None if
the table has no sort key) -> (sort value, item). An item is
{"key": {...key attributes...}, "attributes": {...}}. One lock guards the whole
store, so operations on a store happen one at a time; that is what makes
single-key operations linearizable (design.md, Consistency). Stored items are
never changed in place: an update builds a new item and swaps it in.

Operations (apply): the shard runs them for requests from the coordinator, and
the coordinator in single mode runs them itself, so the two modes cannot drift
apart. Arguments arrive already validated by the coordinator (canonical keys);
apply() checks only that they are present and of the right JSON type.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from .httpserver import Conflict, NotFound, ValidationError
from .tables import sort_value


Item = Dict[str, Any]
Partition = Dict[Optional[str], Tuple[Any, Item]]


class Storage:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tables: Dict[str, Dict[str, Partition]] = {}

    def put(self, table: str, pk: str, sk: Optional[str], sort_val: Any, item: Item, if_not_exists: bool = False) -> Tuple[bool, Optional[Item]]:
        """Returns (created, existing). With if_not_exists and an existing item,
        nothing is written and the existing item is returned."""
        with self._lock:
            part = self._tables.setdefault(table, {}).setdefault(pk, {})
            old = part.get(sk)
            if old is not None and if_not_exists:
                return False, old[1]
            part[sk] = (sort_val, item)
            return old is None, None

    def get(self, table: str, pk: str, sk: Optional[str]) -> Optional[Item]:
        with self._lock:
            entry = self._tables.get(table, {}).get(pk, {}).get(sk)
            return entry[1] if entry else None

    def update(self, table: str, pk: str, sk: Optional[str], attributes: Dict[str, Any]) -> Optional[Item]:
        with self._lock:
            part = self._tables.get(table, {}).get(pk)
            if not part or sk not in part:
                return None
            sort_val, old = part[sk]
            merged = dict(old["attributes"])
            merged.update(attributes)
            new = {"key": old["key"], "attributes": merged}
            part[sk] = (sort_val, new)
            return new

    def delete(self, table: str, pk: str, sk: Optional[str]) -> bool:
        with self._lock:
            parts = self._tables.get(table)
            if not parts or pk not in parts or sk not in parts[pk]:
                return False
            del parts[pk][sk]
            if not parts[pk]:
                del parts[pk]
            return True

    def query(self, table: str, pk: str, limit: int) -> List[Item]:
        with self._lock:
            part = self._tables.get(table, {}).get(pk, {})
            entries = list(part.values())
        entries.sort(key=lambda e: e[0])
        return [item for _, item in entries[:limit]]

    def drop_table(self, table: str) -> bool:
        with self._lock:
            return self._tables.pop(table, None) is not None

    def stats(self) -> Dict[str, int]:
        with self._lock:
            return {t: sum(len(p) for p in parts.values()) for t, parts in self._tables.items()}


OPS = ("put", "get", "exists", "update", "delete", "query", "drop_table", "stats")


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


def project(item: Item, fields: Optional[List[str]]) -> Item:
    if not fields:
        return item
    attrs = item["attributes"]
    return {"key": item["key"], "attributes": {f: attrs[f] for f in fields if f in attrs}}


def _not_found(args: Dict[str, Any]) -> NotFound:
    return NotFound(f"item not found in table {args.get('table')}", "ITEM_NOT_FOUND")


def op_put(s: Storage, a: Dict[str, Any]) -> Dict[str, Any]:
    table, pk, sk = _str(a, "table"), _str(a, "pk"), _sk(a)
    item = {"key": _dict(a, "key"), "attributes": _dict(a, "attributes")}
    try:
        sv = sort_value(sk, a.get("sk_type") or "S") if sk is not None else None
    except ArithmeticError:  # decimal.InvalidOperation: sk_type N with a non-number
        raise ValidationError("'sk' is not a number but 'sk_type' is N") from None
    created, existing = s.put(table, pk, sk, sv, item, bool(a.get("if_not_exists")))
    if existing is not None:
        raise Conflict("item already exists (If-None-Match: *)", "ITEM_EXISTS")
    return {"created": created, "item": item}


def op_get(s: Storage, a: Dict[str, Any]) -> Dict[str, Any]:
    fields = a.get("fields")
    if fields is not None and not (isinstance(fields, list) and all(isinstance(f, str) for f in fields)):
        raise ValidationError("'fields' must be a list of strings")
    item = s.get(_str(a, "table"), _str(a, "pk"), _sk(a))
    if item is None:
        raise _not_found(a)
    return {"item": project(item, fields)}


def op_exists(s: Storage, a: Dict[str, Any]) -> Dict[str, Any]:
    return {"exists": s.get(_str(a, "table"), _str(a, "pk"), _sk(a)) is not None}


def op_update(s: Storage, a: Dict[str, Any]) -> Dict[str, Any]:
    item = s.update(_str(a, "table"), _str(a, "pk"), _sk(a), _dict(a, "attributes"))
    if item is None:
        raise _not_found(a)
    return {"item": item}


def op_delete(s: Storage, a: Dict[str, Any]) -> Dict[str, Any]:
    if not s.delete(_str(a, "table"), _str(a, "pk"), _sk(a)):
        raise _not_found(a)
    return {"deleted": True}


def op_query(s: Storage, a: Dict[str, Any]) -> Dict[str, Any]:
    limit = a.get("limit", 100)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
        raise ValidationError("'limit' must be an integer from 1 to 1000")
    return {"items": s.query(_str(a, "table"), _str(a, "pk"), limit)}


def op_drop_table(s: Storage, a: Dict[str, Any]) -> Dict[str, Any]:
    return {"dropped": s.drop_table(_str(a, "table"))}


def op_stats(s: Storage, a: Dict[str, Any]) -> Dict[str, Any]:
    tables = s.stats()
    return {"tables": tables, "items": sum(tables.values())}


HANDLERS: Dict[str, Callable[[Storage, Dict[str, Any]], Dict[str, Any]]] = {
    "put": op_put, "get": op_get, "exists": op_exists, "update": op_update,
    "delete": op_delete, "query": op_query, "drop_table": op_drop_table, "stats": op_stats,
}


def apply(storage: Storage, op: str, args: Dict[str, Any]) -> Dict[str, Any]:
    handler = HANDLERS.get(op)
    if handler is None:
        raise NotFound(f"unknown operation '{op}'", "NOT_FOUND")
    if not isinstance(args, dict):
        raise ValidationError("request body must be a JSON object")
    return handler(storage, args)
