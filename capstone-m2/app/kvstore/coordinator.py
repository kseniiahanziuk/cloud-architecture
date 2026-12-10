"""Coordinator: the public API (ADR 0004).

single mode:  records are stored in this process (storage.apply on a local Storage).
sharded mode: records are sent to the shard that owns the routing key on the
              ring (ADR 0005, 0006); the coordinator stores no records itself.
Table definitions live here in both modes (tables.Catalog).
"""
from __future__ import annotations

import logging
import platform
import time
from typing import Any, Dict, List, Optional, Tuple

from .client import ShardClient
from .httpserver import Conflict, Request, Response, Router, Unavailable, ValidationError
from .ring import ShardRegistry
from .storage import Storage, apply
from .tables import MAX_PK_BYTES, Catalog, ItemKey, TableDef, canonical, item_key, routing_key, validate_table_name

log = logging.getLogger("kvstore.coordinator")

MODES = ("single", "sharded")


class Coordinator:
    def __init__(self, mode: str = "single", vnodes: int = 128, state_dir: Optional[str] = None,
                 version: str = "dev", heartbeat_seconds: float = 5.0,
                 client: Optional[ShardClient] = None) -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.mode = mode
        self.version = version
        self.started = time.time()
        self.catalog = Catalog(state_dir)
        self.storage = Storage() if mode == "single" else None
        self.registry = ShardRegistry(vnodes, heartbeat_seconds) if mode == "sharded" else None
        self.client = client or ShardClient()
        self.router = self._routes()

    # ---------- routing table ----------
    def _routes(self) -> Router:
        r = Router()
        r.add("GET", "/health", self.health)
        r.add("POST", "/tables", self.create_table)
        r.add("GET", "/tables", self.list_tables)
        r.add("GET", "/tables/{table}", self.describe_table)
        r.add("DELETE", "/tables/{table}", self.delete_table)
        for template in ("/tables/{table}/items/{pk}", "/tables/{table}/items/{pk}/{sk}"):
            r.add("GET", template, self.read_item)
            r.add("HEAD", template, self.item_exists)
            r.add("PUT", template, self.put_item)
            r.add("PATCH", template, self.update_item)
            r.add("DELETE", template, self.delete_item)
        r.add("GET", "/tables/{table}/partitions/{pk}", self.query_partition)
        r.add("POST", "/cluster/shards", self.register_shard)
        r.add("GET", "/cluster/shards", self.list_shards)
        r.add("DELETE", "/cluster/shards/{shard_id}", self.remove_shard)
        r.add("GET", "/cluster/ring", self.ring)
        r.add("GET", "/cluster/route", self.route)
        return r

    # ---------- the one place where single and sharded mode differ ----------
    def _call(self, table: str, pk: str, op: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if self.storage is not None:
            return apply(self.storage, op, args)
        shard = self.registry.owner(routing_key(table, pk))
        return self.client.call(shard.shard_id, shard.url, op, args)

    # ---------- helpers ----------
    def _key(self, req: Request) -> Tuple[TableDef, ItemKey]:
        table = self.catalog.get(validate_table_name(req.params["table"]))
        return table, item_key(table, req.params["pk"], req.params.get("sk"))

    @staticmethod
    def _base_args(table: TableDef, key: ItemKey) -> Dict[str, Any]:
        return {"table": table.name, "pk": key.pk, "sk": key.sk,
                "sk_type": table.sort_key.type if table.sort_key else None}

    @staticmethod
    def _attributes(req: Request, table: TableDef) -> Dict[str, Any]:
        body = req.json()
        if not isinstance(body, dict) or not isinstance(body.get("attributes"), dict):
            raise ValidationError('body must be {"attributes": {...}}')
        extra = set(body) - {"attributes"}
        if extra:
            raise ValidationError(f"unknown fields in body: {', '.join(sorted(extra))}")
        attrs = body["attributes"]
        key_names = {table.partition_key.name} | ({table.sort_key.name} if table.sort_key else set())
        clash = key_names & set(attrs)
        if clash:
            raise ValidationError(f"key attributes go in the path, not in attributes: {', '.join(sorted(clash))}")
        return attrs

    # ---------- health ----------
    def health(self, req: Request) -> Response:
        body: Dict[str, Any] = {
            "status": "ok", "role": "coordinator", "mode": self.mode, "version": self.version,
            "python_version": platform.python_version(),
            "uptime_seconds": round(time.time() - self.started, 1),
            "tables": len(self.catalog.list()),
        }
        if self.registry is not None:
            body["ring_version"] = self.registry.ring().version
            body["shards"] = self.registry.describe()
        return Response(200, body)

    # ---------- tables ----------
    def create_table(self, req: Request) -> Response:
        table = self.catalog.create(TableDef.from_dict(req.json()))
        log.info("table %s registered", table.name)
        return Response(201, table.to_dict())

    def list_tables(self, req: Request) -> Response:
        return Response(200, {"tables": [t.to_dict() for t in self.catalog.list()]})

    def describe_table(self, req: Request) -> Response:
        return Response(200, self.catalog.get(validate_table_name(req.params["table"])).to_dict())

    def delete_table(self, req: Request) -> Response:
        table = self.catalog.get(validate_table_name(req.params["table"]))
        if self.storage is not None:
            self.storage.drop_table(table.name)
        else:
            failed: List[str] = []
            for shard in self.registry.shards():
                try:
                    self.client.call(shard.shard_id, shard.url, "drop_table", {"table": table.name})
                except Unavailable:
                    failed.append(shard.shard_id)
            if failed:
                # The definition stays, so the delete can be repeated once the shards are back.
                raise Unavailable(f"table {table.name} not deleted: shards unavailable: {', '.join(failed)}",
                                  "SHARD_UNAVAILABLE", shard_ids=failed)
        self.catalog.delete(table.name)
        log.info("table %s deleted", table.name)
        return Response(204)

    # ---------- items ----------
    def put_item(self, req: Request) -> Response:
        table, key = self._key(req)
        args = self._base_args(table, key)
        args.update(key=key.key_attrs, attributes=self._attributes(req, table),
                    if_not_exists=req.headers.get("If-None-Match", "").strip() == "*")
        result = self._call(table.name, key.pk, "put", args)
        return Response(201 if result["created"] else 200, result["item"])

    def read_item(self, req: Request) -> Response:
        table, key = self._key(req)
        args = self._base_args(table, key)
        fields = req.arg("fields")
        if fields is not None:
            args["fields"] = [f.strip() for f in fields.split(",") if f.strip()]
        return Response(200, self._call(table.name, key.pk, "get", args)["item"])

    def item_exists(self, req: Request) -> Response:
        table, key = self._key(req)
        exists = self._call(table.name, key.pk, "exists", self._base_args(table, key))["exists"]
        return Response(200 if exists else 404)

    def update_item(self, req: Request) -> Response:
        table, key = self._key(req)
        attrs = self._attributes(req, table)
        if not attrs:
            raise ValidationError("attributes must not be empty for an update")
        args = self._base_args(table, key)
        args["attributes"] = attrs
        return Response(200, self._call(table.name, key.pk, "update", args)["item"])

    def delete_item(self, req: Request) -> Response:
        table, key = self._key(req)
        self._call(table.name, key.pk, "delete", self._base_args(table, key))
        return Response(204)

    def query_partition(self, req: Request) -> Response:
        table = self.catalog.get(validate_table_name(req.params["table"]))
        # Validate the partition key alone; the sort key is not part of a partition query.
        pk = canonical(req.params["pk"], table.partition_key.type, "partition key", MAX_PK_BYTES)
        raw_limit = req.arg("limit") or "100"
        try:
            limit = int(raw_limit)
        except ValueError:
            raise ValidationError("limit must be an integer") from None
        args = {"table": table.name, "pk": pk, "limit": limit}
        return Response(200, self._call(table.name, pk, "query", args))

    # ---------- cluster ----------
    def _require_sharded(self) -> ShardRegistry:
        if self.registry is None:
            raise Conflict("the coordinator runs in single mode and has no shards", "SINGLE_MODE")
        return self.registry

    def register_shard(self, req: Request) -> Response:
        reg = self._require_sharded()
        body = req.json()
        if not isinstance(body, dict):
            raise ValidationError("body must be a JSON object")
        created, version = reg.register(body.get("shard_id"), body.get("url"), body.get("tables"))
        if created:
            log.info("shard %s registered at %s, ring version %d, ownership %s",
                     body["shard_id"], body["url"], version, reg.ring().describe()["ownership"])
        return Response(201 if created else 200, {
            "shard_id": body["shard_id"], "ring_version": version,
            "shards": len(reg.shards()), "heartbeat_seconds": reg.heartbeat_seconds})

    def list_shards(self, req: Request) -> Response:
        if self.registry is None:
            return Response(200, {"mode": "single", "ring_version": 0, "shards": []})
        return Response(200, {"mode": "sharded", "ring_version": self.registry.ring().version,
                              "shards": self.registry.describe()})

    def remove_shard(self, req: Request) -> Response:
        version = self._require_sharded().remove(req.params["shard_id"])
        log.warning("shard %s removed by request, ring version %d; its keys now route elsewhere and "
                    "are not migrated (M2)", req.params["shard_id"], version)
        return Response(204)

    def ring(self, req: Request) -> Response:
        body = self._require_sharded().ring().describe()
        return Response(200, body)

    def route(self, req: Request) -> Response:
        name, pk_raw = req.arg("table"), req.arg("pk")
        if not name or pk_raw is None:
            raise ValidationError("query parameters 'table' and 'pk' are required")
        table = self.catalog.get(validate_table_name(name))
        pk = canonical(pk_raw, table.partition_key.type, "partition key", MAX_PK_BYTES)
        if self.registry is None:
            return Response(200, {"table": table.name, "pk": pk, "shard_id": "local", "url": None})
        body = {"table": table.name, "pk": pk}
        body.update(self.registry.route(routing_key(table.name, pk)))
        return Response(200, body)
