"""Tables: definitions, key validation, the routing key (ADR 0006) and the catalog.

The catalog holds the table definitions on the coordinator. With a state
directory it is written to <dir>/catalog.json after every change (temporary
file, fsync, rename), so a coordinator restart keeps its tables. Records are
kept by the replicas in their replication logs (M3, replog.py).
"""
from __future__ import annotations

import decimal
import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Union

from .httpserver import Conflict, NotFound, ValidationError


TABLE_NAME = re.compile(r"^[A-Za-z0-9_.-]{3,255}$")
KEY_TYPES = ("S", "N")
MAX_PK_BYTES = 2048   # DynamoDB limits, kept for familiarity
MAX_SK_BYTES = 1024
NUMBER_DIGITS = 38    # DynamoDB number precision

# Rounding a key would silently merge two different keys, so the context refuses it.
_NUM_CTX = decimal.Context(prec=NUMBER_DIGITS, traps=[decimal.Inexact, decimal.InvalidOperation, decimal.Overflow])


@dataclass(frozen=True)
class KeyAttr:
    name: str
    type: str

    @classmethod
    def from_dict(cls, d: Any, what: str) -> "KeyAttr":
        if not isinstance(d, dict):
            raise ValidationError(f"{what} must be an object with 'name' and 'type'")
        name, typ = d.get("name"), d.get("type")
        if not isinstance(name, str) or not 1 <= len(name) <= 255:
            raise ValidationError(f"{what}.name must be a string of 1 to 255 characters")
        if typ not in KEY_TYPES:
            raise ValidationError(f"{what}.type must be one of {', '.join(KEY_TYPES)}")
        return cls(name, typ)

    def to_dict(self) -> Dict[str, str]:
        return {"name": self.name, "type": self.type}


@dataclass(frozen=True)
class TableDef:
    name: str
    partition_key: KeyAttr
    sort_key: Optional[KeyAttr] = None

    @classmethod
    def from_dict(cls, d: Any) -> "TableDef":
        if not isinstance(d, dict):
            raise ValidationError("table definition must be a JSON object")
        name = d.get("name")
        validate_table_name(name)
        pk = KeyAttr.from_dict(d.get("partition_key"), "partition_key")
        sk = None
        if d.get("sort_key") is not None:
            sk = KeyAttr.from_dict(d["sort_key"], "sort_key")
            if sk.name == pk.name:
                raise ValidationError("sort_key.name must differ from partition_key.name")
        unknown = set(d) - {"name", "partition_key", "sort_key"}
        if unknown:
            raise ValidationError(f"unknown fields in table definition: {', '.join(sorted(unknown))}")
        return cls(name, pk, sk)

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"name": self.name, "partition_key": self.partition_key.to_dict()}
        if self.sort_key:
            out["sort_key"] = self.sort_key.to_dict()
        return out


def validate_table_name(name: Any) -> str:
    if not isinstance(name, str) or not TABLE_NAME.match(name):
        raise ValidationError("table name must match [A-Za-z0-9_.-]{3,255}")
    return name


def canonical(raw: str, typ: str, what: str, max_bytes: int) -> str:
    """Canonical text form of a key value as it arrives in the URL path.

    S: the string itself (non-empty, at most max_bytes in UTF-8).
    N: a decimal number without exponent and without trailing zeros, so that
       "10", "10.0" and "1E+1" are the same key. Up to 38 significant digits.
    """
    if typ == "S":
        if raw == "":
            raise ValidationError(f"{what} must not be empty")
        if len(raw.encode("utf-8")) > max_bytes:
            raise ValidationError(f"{what} is longer than {max_bytes} bytes")
        return raw
    try:
        d = decimal.Decimal(raw.strip())
    except decimal.InvalidOperation:
        raise ValidationError(f"{what} must be a number for key type N, got {raw!r}") from None
    if not d.is_finite():
        raise ValidationError(f"{what} must be a finite number")
    try:
        d = _NUM_CTX.plus(d)
        d = _NUM_CTX.normalize(d)
    except (decimal.Inexact, decimal.Overflow, decimal.InvalidOperation):
        raise ValidationError(f"{what} has more than {NUMBER_DIGITS} significant digits") from None
    if d.is_zero():
        return "0"  # also folds -0 into 0
    if not -130 <= d.adjusted() <= 125:
        raise ValidationError(f"{what} is out of range (1E-130 to 9.99E+125, as in DynamoDB)")
    return format(d, "f")


def typed(canon: str, typ: str) -> Union[str, int, float]:
    """Key value as returned to clients in JSON."""
    if typ == "S":
        return canon
    return int(canon) if "." not in canon else float(canon)


def sort_value(canon: str, typ: str) -> Union[str, decimal.Decimal]:
    """Value used to order items inside a partition."""
    return decimal.Decimal(canon) if typ == "N" else canon


def routing_key(table: str, pk_canon: str) -> bytes:
    """Bytes hashed onto the ring: table name, a zero byte, canonical partition key.
    The sort key is deliberately not part of it (ADR 0006)."""
    return table.encode("utf-8") + b"\x00" + pk_canon.encode("utf-8")


@dataclass(frozen=True)
class ItemKey:
    pk: str                      # canonical partition key
    sk: Optional[str]            # canonical sort key or None
    key_attrs: Dict[str, Any]    # {pk_name: value, sk_name: value} as returned to clients


def item_key(table: TableDef, pk_raw: str, sk_raw: Optional[str]) -> ItemKey:
    """Validate the key parts of a request against the table definition."""
    pk = canonical(pk_raw, table.partition_key.type, "partition key", MAX_PK_BYTES)
    attrs: Dict[str, Any] = {table.partition_key.name: typed(pk, table.partition_key.type)}
    if table.sort_key is None:
        if sk_raw is not None:
            raise ValidationError(f"table {table.name} has no sort key; use /items/{{pk}}")
        return ItemKey(pk, None, attrs)
    if sk_raw is None:
        raise ValidationError(f"table {table.name} has sort key '{table.sort_key.name}'; use /items/{{pk}}/{{sk}}")
    sk = canonical(sk_raw, table.sort_key.type, "sort key", MAX_SK_BYTES)
    attrs[table.sort_key.name] = typed(sk, table.sort_key.type)
    return ItemKey(pk, sk, attrs)


log = logging.getLogger("kvstore.catalog")


class Catalog:
    def __init__(self, state_dir: Optional[str] = None) -> None:
        self._lock = threading.Lock()
        self._tables: Dict[str, TableDef] = {}
        self._path = os.path.join(state_dir, "catalog.json") if state_dir else None
        if self._path and os.path.exists(self._path):
            with open(self._path, encoding="utf-8") as f:
                for d in json.load(f).get("tables", []):
                    t = TableDef.from_dict(d)
                    self._tables[t.name] = t
            log.info("loaded %d table(s) from %s", len(self._tables), self._path)

    def _save(self) -> None:
        if not self._path:
            return
        os.makedirs(os.path.dirname(self._path), exist_ok=True)
        tmp = self._path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"tables": [t.to_dict() for t in self._tables.values()]}, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._path)

    def create(self, table: TableDef) -> TableDef:
        with self._lock:
            if table.name in self._tables:
                raise Conflict(f"table {table.name} already exists", "TABLE_EXISTS")
            self._tables[table.name] = table
            self._save()
            return table

    def get(self, name: str) -> TableDef:
        t = self._tables.get(name)
        if t is None:
            raise NotFound(f"table {name} does not exist", "TABLE_NOT_FOUND")
        return t

    def list(self) -> List[TableDef]:
        return sorted(self._tables.values(), key=lambda t: t.name)

    def delete(self, name: str) -> None:
        with self._lock:
            if name not in self._tables:
                raise NotFound(f"table {name} does not exist", "TABLE_NOT_FOUND")
            del self._tables[name]
            self._save()
