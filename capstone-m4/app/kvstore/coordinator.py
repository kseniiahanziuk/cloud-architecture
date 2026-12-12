"""Coordinator: the public API (ADR 0004).

single mode:  records are stored in this process (storage.Store, no replicas).
sharded mode: the routing key picks the shard on the ring (ADR 0005, 0006).
              M3: a shard is a replica set (ADR 0009). Writes go to the
              shard's leader, which replicates them before it answers; reads
              ask R replicas of the shard and return the newest answer
              (quorum.py). The coordinator stores no records itself.
Table definitions live here in both modes (tables.Catalog).

M4 (ADRs 0013 to 0018):
- every route has an operation name for metrics and logs; GET /metrics is this
  node's counters, GET /cluster/metrics adds every replica's /metrics and the
  cluster view (replicas up, follower lag, items and requests per shard) in one
  answer for the monitor on the bench host;
- writes may carry X-Kv-Timestamp (Last-Write-Wins, ADR 0017); answers carry
  X-Kv-Timestamp, and a write that lost carries X-Kv-Conflict: lost;
- requests with X-Agent-Key are checked by agent.AgentPolicy (ADR 0015).
"""
from __future__ import annotations

import logging
import platform
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Tuple

from . import merkle, obs
from .agent import AgentPolicy
from .client import ShardClient
from .httpserver import Conflict, KvError, NotFound, Request, Response, Router, Unavailable, ValidationError
from .quorum import QuorumReader, merge_get_ts, merge_query, newest
from .replica import QuorumSettings
from .ring import ShardRegistry
from .storage import Store, ts_header
from .tables import MAX_PK_BYTES, Catalog, ItemKey, TableDef, canonical, item_key, routing_key, validate_table_name

log = logging.getLogger("kvstore.coordinator")

MODES = ("single", "sharded")


class Coordinator:
    def __init__(self, mode: str = "single", vnodes: int = 128, state_dir: Optional[str] = None,
                 version: str = "dev", heartbeat_seconds: float = 5.0,
                 client: Optional[ShardClient] = None, settings: Optional[QuorumSettings] = None,
                 hedge_delay: float = 0.05, skip_after_failure: float = 5.0,
                 agent: Optional[AgentPolicy] = None) -> None:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.mode = mode
        self.version = version
        self.started = time.time()
        self.settings = settings or QuorumSettings()
        self.catalog = Catalog(state_dir)
        self.store = Store() if mode == "single" else None
        self.client = client or ShardClient()
        self.metrics = obs.Metrics()
        self.agent = agent or AgentPolicy(None)
        self._metrics_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="metrics")
        self.registry: Optional[ShardRegistry] = None
        self.quorum: Optional[QuorumReader] = None
        if mode == "sharded":
            self.registry = ShardRegistry(vnodes, heartbeat_seconds, self.settings.n, skip_after_failure)
            self.quorum = QuorumReader(self.client, self.registry, self.settings.r, hedge_delay)
        self.router = self._routes()

    # ---------- routing table ----------
    def _routes(self) -> Router:
        r = Router()
        r.add("GET", "/health", self.health, "health")
        r.add("GET", "/metrics", self.metrics_handler, "metrics")
        r.add("GET", "/cluster/metrics", self.cluster_metrics, "metrics")
        r.add("POST", "/tables", self.create_table, "create_table")
        r.add("GET", "/tables", self.list_tables, "list_tables")
        r.add("GET", "/tables/{table}", self.describe_table, "describe_table")
        r.add("DELETE", "/tables/{table}", self.delete_table, "delete_table")
        for template in ("/tables/{table}/items/{pk}", "/tables/{table}/items/{pk}/{sk}"):
            r.add("GET", template, self.read_item, "get")
            r.add("HEAD", template, self.item_exists, "exists")
            r.add("PUT", template, self.put_item, "put")
            r.add("PATCH", template, self.update_item, "update")
            r.add("DELETE", template, self.delete_item, "delete")
        r.add("GET", "/tables/{table}/partitions/{pk}", self.query_partition, "query")
        r.add("POST", "/cluster/shards", self.register_shard, "heartbeat")
        r.add("GET", "/cluster/shards", self.list_shards, "cluster")
        r.add("DELETE", "/cluster/shards/{shard_id}", self.remove_shard, "cluster")
        r.add("DELETE", "/cluster/shards/{shard_id}/replicas/{replica_id}", self.remove_replica, "cluster")
        r.add("GET", "/cluster/shards/{shard_id}/divergence", self.divergence, "cluster")
        r.add("GET", "/cluster/ring", self.ring, "cluster")
        r.add("GET", "/cluster/route", self.route, "cluster")
        r.add("GET", "/cluster/quorum", self.quorum_info, "cluster")
        r.before = self.agent.check
        return r

    # ---------- where single and sharded mode differ ----------
    def _write(self, table: str, pk: str, op: str, args: Dict[str, Any]) -> Dict[str, Any]:
        if self.store is not None:
            return self.store.write(op, args)[0]
        shard = self.registry.owner(routing_key(table, pk))
        self.metrics.incr(f"shard_requests.{shard.shard_id}")
        leader = self.registry.leader_of(shard)
        return self.client.call(leader.replica_id, leader.url, op, args)

    def _read(self, table: str, pk: str, op: str, args: Dict[str, Any]) -> List[Dict[str, Any]]:
        if self.store is not None:
            return [self.store.read(op, args)]
        shard = self.registry.owner(routing_key(table, pk))
        self.metrics.incr(f"shard_requests.{shard.shard_id}")
        return self.quorum.read(shard, op, args)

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

    @staticmethod
    def _version_header(version: Any, ts: Any = None) -> Dict[str, str]:
        h = {"X-Kv-Version": str(version)} if isinstance(version, int) else {}
        if isinstance(ts, (list, tuple)) and len(ts) == 2:
            h["X-Kv-Timestamp"] = ts_header((int(ts[0]), int(ts[1])))
        return h

    @staticmethod
    def _client_ts(req: Request) -> Optional[int]:
        raw = req.headers.get("X-Kv-Timestamp")
        if raw is None:
            return None
        try:
            value = int(raw.strip())
        except ValueError:
            raise ValidationError("X-Kv-Timestamp must be an integer number of milliseconds since the epoch") from None
        if value < 0:
            raise ValidationError("X-Kv-Timestamp must not be negative")
        return value

    def _lost(self, result: Dict[str, Any]) -> Response:
        """A write that lost under Last-Write-Wins (ADR 0017): 200, nothing changed."""
        winner_ts = result.get("ts")
        body = {"conflict": "lost", "message": "a copy with a newer or equal timestamp is stored; this write was "
                                               "not applied (Last-Write-Wins)",
                "your_timestamp": (result.get("client_ts") or [None])[0],
                "winner": result.get("item"), "winner_version": result.get("version"),
                "winner_timestamp": ts_header(tuple(winner_ts)) if winner_ts else None}
        headers = self._version_header(result.get("version"), winner_ts)
        headers["X-Kv-Conflict"] = "lost"
        return Response(200, body, headers)

    # ---------- health ----------
    def health(self, req: Request) -> Response:
        body: Dict[str, Any] = {
            "status": "ok", "role": "coordinator", "mode": self.mode, "version": self.version,
            "python_version": platform.python_version(),
            "uptime_seconds": round(time.time() - self.started, 1),
            "tables": len(self.catalog.list()),
        }
        body["agent_access"] = self.agent.describe()
        if self.registry is not None:
            body["quorum"] = self.settings.to_dict()
            body["ring_version"] = self.registry.ring().version
            body["shards"] = self.registry.describe()
        return Response(200, body)

    # ---------- metrics (ADR 0013) ----------
    def metrics_handler(self, req: Request) -> Response:
        snap = self.metrics.snapshot()
        snap.update(node="coordinator", role="coordinator")
        return Response(200, snap)

    def _replica_metrics(self, rep) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        try:
            return self.client.get(rep.replica_id, rep.url, "/metrics", timeout=2.0, log_call=False), None
        except KvError as e:
            return None, e.message

    def cluster_metrics(self, req: Request) -> Response:
        """Everything the monitor publishes, in one answer: this node's
        metrics, every registered replica's /metrics, and the cluster view."""
        own = self.metrics.snapshot()
        own.update(node="coordinator", role="coordinator")
        body: Dict[str, Any] = {"taken": time.time(), "coordinator": own, "replicas": {}, "shards": {}}
        if self.registry is None:
            return Response(200, body)
        reps = [(s, r) for s in self.registry.shards() for r in sorted(s.replicas.values(), key=lambda x: x.replica_id)]
        trace = obs.current_trace()
        fetched = list(self._metrics_pool.map(obs.with_trace(self._replica_metrics, trace), [r for _, r in reps]))
        now = time.time()
        for (shard, rep), (snap, err) in zip(reps, fetched):
            state = self.registry.state(rep, now)
            body["replicas"][rep.replica_id] = {
                "shard_id": shard.shard_id, "role": rep.role, "state": state,
                "up": state == "up" and snap is not None, "error": err, "metrics": snap,
                "seconds_since_heartbeat": round(now - rep.last_seen, 1)}
        counters = own.get("counters", {})
        for shard in self.registry.shards():
            leader = shard.leader
            status = (leader.status if leader else {}) or {}
            lag_entries = status.get("follower_lag", {})
            lag_seconds = status.get("follower_lag_seconds", {})
            # prefer the leader's live answer over its last heartbeat
            live = body["replicas"].get(leader.replica_id, {}).get("metrics") if leader else None
            if live:
                lag_entries = live.get("follower_lag", lag_entries)
                lag_seconds = live.get("follower_lag_seconds", lag_seconds)
            body["shards"][shard.shard_id] = {
                "leader": leader.replica_id if leader else None,
                "leader_up": bool(leader and body["replicas"].get(leader.replica_id, {}).get("up")),
                "replicas_up": sum(1 for r in shard.replicas if body["replicas"].get(r, {}).get("up")),
                "replicas": len(shard.replicas),
                "items": (live or {}).get("items", sum(shard.tables.values())),
                "requests": counters.get(f"shard_requests.{shard.shard_id}", 0),
                "follower_lag": lag_entries, "follower_lag_seconds": lag_seconds}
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
        if self.store is not None:
            self.store.write("drop_table", {"table": table.name})
        else:
            failed: List[str] = []
            for shard in self.registry.shards():
                try:
                    leader = self.registry.leader_of(shard)
                    self.client.call(leader.replica_id, leader.url, "drop_table", {"table": table.name})
                except Unavailable:
                    failed.append(shard.shard_id)
            if failed:
                # The definition stays, so the delete can be repeated once the shards are back.
                raise Unavailable(f"table {table.name} not deleted: shards unavailable or without a write "
                                  f"quorum: {', '.join(failed)}", "SHARD_UNAVAILABLE", shard_ids=failed)
        self.catalog.delete(table.name)
        log.info("table %s deleted", table.name)
        return Response(204)

    # ---------- items ----------
    def put_item(self, req: Request) -> Response:
        table, key = self._key(req)
        args = self._base_args(table, key)
        agent = bool(req.log_fields.get("agent"))
        args.update(key=key.key_attrs, attributes=self._attributes(req, table),
                    # agents may only create (ADR 0015)
                    if_not_exists=agent or req.headers.get("If-None-Match", "").strip() == "*",
                    client_ts=self._client_ts(req))
        result = self._write(table.name, key.pk, "put", args)
        if result.get("conflict") == "lost":
            return self._lost(result)
        return Response(201 if result["created"] else 200, result["item"],
                        self._version_header(result.get("version"), result.get("ts")))

    def read_item(self, req: Request) -> Response:
        table, key = self._key(req)
        fields = req.arg("fields")
        wanted = [f.strip() for f in fields.split(",") if f.strip()] if fields is not None else None
        item, version, ts = merge_get_ts(self._read(table.name, key.pk, "get", self._base_args(table, key)), wanted)
        if item is None:
            raise NotFound(f"item not found in table {table.name}", "ITEM_NOT_FOUND")
        return Response(200, item, self._version_header(version, ts))

    def item_exists(self, req: Request) -> Response:
        table, key = self._key(req)
        best = newest(self._read(table.name, key.pk, "exists", self._base_args(table, key)))
        return Response(200 if best.get("found") else 404, None,
                        self._version_header(best.get("version"), best.get("ts")))

    def update_item(self, req: Request) -> Response:
        table, key = self._key(req)
        attrs = self._attributes(req, table)
        if not attrs:
            raise ValidationError("attributes must not be empty for an update")
        args = self._base_args(table, key)
        args["attributes"] = attrs
        args["client_ts"] = self._client_ts(req)
        result = self._write(table.name, key.pk, "update", args)
        if result.get("conflict") == "lost":
            return self._lost(result)
        return Response(200, result["item"], self._version_header(result.get("version"), result.get("ts")))

    def delete_item(self, req: Request) -> Response:
        table, key = self._key(req)
        args = self._base_args(table, key)
        args["client_ts"] = self._client_ts(req)
        result = self._write(table.name, key.pk, "delete", args)
        if result.get("conflict") == "lost":
            return self._lost(result)
        return Response(204, None, self._version_header(result.get("version"), result.get("ts")))

    def query_partition(self, req: Request) -> Response:
        table = self.catalog.get(validate_table_name(req.params["table"]))
        # Validate the partition key alone; the sort key is not part of a partition query.
        pk = canonical(req.params["pk"], table.partition_key.type, "partition key", MAX_PK_BYTES)
        raw_limit = req.arg("limit") or "100"
        try:
            limit = int(raw_limit)
        except ValueError:
            raise ValidationError("limit must be an integer") from None
        if not 1 <= limit <= 1000:
            raise ValidationError("'limit' must be an integer from 1 to 1000")
        answers = self._read(table.name, pk, "query", {"table": table.name, "pk": pk})
        sk_type = table.sort_key.type if table.sort_key else None
        return Response(200, {"items": merge_query(answers, sk_type, limit)})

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
        created, version = reg.register(body.get("shard_id"), body.get("url"), body.get("tables"),
                                        body.get("replica_id"), body.get("role"), body.get("status"))
        shard = reg.shard(body["shard_id"])
        if created:
            log.info("replica %s (%s) of shard %s registered at %s; ring version %d, ownership %s",
                     body.get("replica_id") or body["shard_id"] + "-1", body.get("role") or "leader",
                     body["shard_id"], body["url"], version, reg.ring().describe()["ownership"])
        return Response(201 if created else 200, {
            "shard_id": body["shard_id"], "replica_id": body.get("replica_id"), "ring_version": version,
            "shards": len(reg.shards()), "replicas": len(shard.replicas),
            "heartbeat_seconds": reg.heartbeat_seconds})

    def list_shards(self, req: Request) -> Response:
        if self.registry is None:
            return Response(200, {"mode": "single", "ring_version": 0, "shards": []})
        return Response(200, {"mode": "sharded", "ring_version": self.registry.ring().version,
                              "quorum": self.settings.to_dict(), "shards": self.registry.describe()})

    def remove_shard(self, req: Request) -> Response:
        version = self._require_sharded().remove(req.params["shard_id"])
        log.warning("shard %s removed by request, ring version %d; its keys now route elsewhere and "
                    "are not migrated", req.params["shard_id"], version)
        return Response(204)

    def remove_replica(self, req: Request) -> Response:
        self._require_sharded().remove_replica(req.params["shard_id"], req.params["replica_id"])
        log.warning("replica %s of %s removed by request", req.params["replica_id"], req.params["shard_id"])
        return Response(204)

    def ring(self, req: Request) -> Response:
        return Response(200, self._require_sharded().ring().describe())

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

    def quorum_info(self, req: Request) -> Response:
        reg = self._require_sharded()
        body = self.quorum.describe()
        body["settings"] = self.settings.to_dict()
        body["shards"] = {s.shard_id: [r.replica_id for r in reg.read_order(s)] for s in reg.shards()}
        return Response(200, body)

    def divergence(self, req: Request) -> Response:
        """Compare every replica of a shard with its leader through the Merkle
        trees (merkle.py). Optional M3 task: anti-entropy without the log."""
        reg = self._require_sharded()
        shard = reg.shard(req.params["shard_id"])
        reference = shard.leader or (sorted(shard.replicas.values(), key=lambda r: r.replica_id) or [None])[0]
        if reference is None:
            raise Unavailable(f"shard {shard.shard_id} has no replicas", "NO_LEADER")

        def fetch(rep):
            def nodes(level: int, idx: List[int]) -> Dict[str, str]:
                body = self.client.get(rep.replica_id, rep.url, "/internal/replication/merkle",
                                       {"level": level, "nodes": ",".join(map(str, idx))})
                fetch.last_versions[rep.replica_id] = body.get("last_version")
                return body["hashes"]
            return nodes

        def bucket(rep):
            return lambda b: self.client.get(rep.replica_id, rep.url, f"/internal/replication/merkle/{b}")["keys"]

        fetch.last_versions = {}  # type: ignore[attr-defined]
        result: Dict[str, Any] = {"shard_id": shard.shard_id, "reference": reference.replica_id, "replicas": {}}
        for rep in sorted(shard.replicas.values(), key=lambda r: r.replica_id):
            if rep.replica_id == reference.replica_id:
                continue
            try:
                result["replicas"][rep.replica_id] = merkle.diverging_keys(
                    fetch(reference), fetch(rep), bucket(reference), bucket(rep))
            except Unavailable as e:
                result["replicas"][rep.replica_id] = {"error": e.message}
        result["last_versions"] = fetch.last_versions  # type: ignore[attr-defined]
        result["note"] = ("a write in flight can be on the leader before a follower; a difference is real "
                          "if it is still there on a second check with no writes running")
        return Response(200, result)
