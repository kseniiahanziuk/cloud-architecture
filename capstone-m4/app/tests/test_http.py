"""HTTP tests: real servers on free local ports, in-process.

- kv-api scenarios, run against single mode and against a coordinator with two
  shards of three replicas each (N=3, W=2, R=2);
- shard-routing scenarios: placement on the owning shard, registration, failures;
- replication (ADR 0009 to 0012): leader and followers, acknowledgements, quorum
  reads, followers that are down, restarted or empty, log mismatches, data
  that survives a restart of every node, anti-entropy;
- every served route is documented in api/openapi.yaml (needs PyYAML, skipped without it).
"""
import http.client
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from kvstore.client import ShardClient
from kvstore.coordinator import Coordinator
from kvstore.httpserver import serve
from kvstore.replica import QuorumSettings, ReplicaNode
from kvstore.tables import routing_key

try:
    import yaml
except ImportError:  # PyYAML is a dev-only dependency (CI installs it)
    yaml = None

SPEC = os.path.join(os.path.dirname(__file__), "..", "..", "api", "openapi.yaml")


class Running:
    def __init__(self, router, app=None, port: int = 0) -> None:
        self.app = app
        self.server = serve("127.0.0.1", port, router, metrics=getattr(app, "metrics", None))
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if isinstance(self.app, ReplicaNode):
            self.app.stop()
        self.server.stop()


def start_coordinator(mode: str = "single", state_dir: Optional[str] = None, heartbeat: float = 0.2,
                      vnodes: int = 128, port: int = 0, client=None, settings=None,
                      hedge: float = 0.05) -> Running:
    app = Coordinator(mode, vnodes, state_dir, "test", heartbeat, client, settings, hedge_delay=hedge,
                      skip_after_failure=1.0)
    return Running(app.router, app, port)


class ReplicaSet:
    """One shard: a leader and N-1 followers, each with its own data directory."""

    def __init__(self, shard_id: str, coordinator_url: Optional[str], base_dir: str, n: int = 3,
                 settings: Optional[QuorumSettings] = None, ack_timeout: float = 0.5, heartbeat: float = 0.2):
        self.shard_id, self.coordinator_url, self.base_dir = shard_id, coordinator_url, base_dir
        self.settings = settings or QuorumSettings()
        self.ack_timeout, self.heartbeat = ack_timeout, heartbeat
        self.nodes: Dict[str, Running] = {}
        self.ports: Dict[str, int] = {}
        self.leader_id = f"{shard_id}-1"
        self.start(self.leader_id)
        for i in range(2, n + 1):
            self.start(f"{shard_id}-{i}")

    def dir(self, rid: str) -> str:
        return os.path.join(self.base_dir, rid)

    def start(self, rid: str) -> Running:
        role = "leader" if rid == self.leader_id else "follower"
        leader_url = None if role == "leader" else self.nodes[self.leader_id].url if self.leader_id in self.nodes \
            else f"http://127.0.0.1:{self.ports[self.leader_id]}"
        node = ReplicaNode(self.shard_id, rid, role, self.dir(rid), "", self.coordinator_url, leader_url,
                           self.settings, "test", self.heartbeat, self.ack_timeout, poll_wait=1.0)
        running = Running(node.router, node, self.ports.get(rid, 0))
        node.advertise_url = running.url
        self.ports[rid] = running.port
        node.start()
        self.nodes[rid] = running
        return running

    def stop(self, rid: str) -> None:
        self.nodes.pop(rid).stop()

    def node(self, rid: str) -> ReplicaNode:
        return self.nodes[rid].app

    @property
    def leader(self) -> ReplicaNode:
        return self.node(self.leader_id)

    def stop_all(self) -> None:
        for rid in list(self.nodes):
            self.stop(rid)


def wait_until(predicate, timeout: float = 5.0, interval: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def registered(coord: Running, shards: int, replicas: int = 3) -> bool:
    reg = coord.app.registry.shards()
    return len(reg) == shards and all(len(s.replicas) == replicas for s in reg)


class Http:
    """Client that keeps one connection open, like YCSB does."""

    def __init__(self, base_url: str) -> None:
        host, port = base_url.replace("http://", "").split(":")
        self.conn = http.client.HTTPConnection(host, int(port), timeout=5)

    def __call__(self, method: str, path: str, body: Any = None,
                 headers: Optional[Dict[str, str]] = None) -> Tuple[int, Any, Dict[str, str]]:
        data = None if body is None else json.dumps(body).encode()
        h = {"Content-Type": "application/json"} if data is not None else {}
        h.update(headers or {})
        self.conn.request(method, path, data, h)
        resp = self.conn.getresponse()
        raw = resp.read()
        return resp.status, (json.loads(raw) if raw else None), dict(resp.getheaders())

    def close(self) -> None:
        self.conn.close()


USERS = {"name": "users", "partition_key": {"name": "id", "type": "S"}}


ORDERS = {"name": "orders", "partition_key": {"name": "customer", "type": "S"},
          "sort_key": {"name": "order_no", "type": "N"}}


class ApiScenarios:
    """Mixin; subclasses provide setUp that sets self.coord and self.http."""

    def table(self, d=USERS):
        status, body, _ = self.http("POST", "/tables", d)
        self.assertEqual(status, 201, body)

    # --- tables ---
    def test_register_list_describe(self):
        self.table()
        self.assertEqual(self.http("GET", "/tables")[1], {"tables": [USERS]})
        self.assertEqual(self.http("GET", "/tables/users")[1], USERS)

    def test_register_twice(self):
        self.table()
        status, body, _ = self.http("POST", "/tables", USERS)
        self.assertEqual((status, body["error"]["code"]), (409, "TABLE_EXISTS"))

    def test_register_invalid(self):
        for bad in ({"name": "x", "partition_key": {"name": "id", "type": "S"}},
                    {"name": "users", "partition_key": {"name": "id", "type": "BOOL"}}):
            status, body, _ = self.http("POST", "/tables", bad)
            self.assertEqual((status, body["error"]["code"]), (400, "VALIDATION_ERROR"))
        status, body, _ = self.http("POST", "/tables", None)
        self.assertEqual(status, 400)

    def test_delete_table(self):
        self.table()
        self.http("PUT", "/tables/users/items/u1", {"attributes": {"a": 1}})
        self.assertEqual(self.http("DELETE", "/tables/users")[0], 204)
        self.assertEqual(self.http("GET", "/tables/users/items/u1")[1]["error"]["code"], "TABLE_NOT_FOUND")
        self.table()  # re-created table is empty
        self.assertEqual(self.http("GET", "/tables/users/items/u1")[0], 404)

    # --- items ---
    def test_create_read_exists_update_delete(self):
        self.table()
        status, body, _ = self.http("PUT", "/tables/users/items/u1", {"attributes": {"name": "Ada", "n": 1}})
        self.assertEqual(status, 201)
        self.assertEqual(body, {"key": {"id": "u1"}, "attributes": {"name": "Ada", "n": 1}})
        self.assertEqual(self.http("GET", "/tables/users/items/u1")[1]["attributes"], {"name": "Ada", "n": 1})
        status, body, headers = self.http("HEAD", "/tables/users/items/u1")
        self.assertEqual((status, body), (200, None))
        status, body, _ = self.http("PATCH", "/tables/users/items/u1", {"attributes": {"n": 2, "x": True}})
        self.assertEqual((status, body["attributes"]), (200, {"name": "Ada", "n": 2, "x": True}))
        self.assertEqual(self.http("DELETE", "/tables/users/items/u1")[0], 204)
        self.assertEqual(self.http("GET", "/tables/users/items/u1")[1]["error"]["code"], "ITEM_NOT_FOUND")
        self.assertEqual(self.http("HEAD", "/tables/users/items/u1")[0], 404)
        self.assertEqual(self.http("DELETE", "/tables/users/items/u1")[0], 404)

    def test_replace(self):
        self.table()
        self.http("PUT", "/tables/users/items/u1", {"attributes": {"a": 1, "b": 2}})
        status, body, _ = self.http("PUT", "/tables/users/items/u1", {"attributes": {"c": 3}})
        self.assertEqual((status, body["attributes"]), (200, {"c": 3}))

    def test_create_only_if_absent(self):
        self.table()
        h = {"If-None-Match": "*"}
        self.assertEqual(self.http("PUT", "/tables/users/items/u1", {"attributes": {"a": 1}}, h)[0], 201)
        status, body, _ = self.http("PUT", "/tables/users/items/u1", {"attributes": {"a": 2}}, h)
        self.assertEqual((status, body["error"]["code"]), (409, "ITEM_EXISTS"))
        self.assertEqual(self.http("GET", "/tables/users/items/u1")[1]["attributes"], {"a": 1})

    def test_update_missing_item(self):
        self.table()
        self.assertEqual(self.http("PATCH", "/tables/users/items/nope", {"attributes": {"a": 1}})[0], 404)

    def test_projection(self):
        self.table()
        self.http("PUT", "/tables/users/items/u1", {"attributes": {f"field{i}": str(i) for i in range(5)}})
        body = self.http("GET", "/tables/users/items/u1?fields=field1,field3")[1]
        self.assertEqual(body["attributes"], {"field1": "1", "field3": "3"})

    def test_key_with_slash_and_unicode(self):
        self.table()
        key = "a/b ü"
        path = "/tables/users/items/" + quote(key, safe="")
        self.assertEqual(self.http("PUT", path, {"attributes": {"v": 1}})[0], 201)
        self.assertEqual(self.http("GET", path)[1]["key"], {"id": key})

    def test_bad_bodies(self):
        self.table()
        for body in ({"name": "no attributes"}, {"attributes": [1]}, {"attributes": {}, "extra": 1},
                     {"attributes": {"id": "clash"}}):
            status, resp, _ = self.http("PUT", "/tables/users/items/u1", body)
            self.assertEqual(status, 400, (body, resp))
        self.assertEqual(self.http("PATCH", "/tables/users/items/u1", {"attributes": {}})[0], 400)

    def test_unknown_table_and_endpoint_and_method(self):
        status, body, _ = self.http("GET", "/tables/nothere/items/u1")
        self.assertEqual((status, body["error"]["code"]), (404, "TABLE_NOT_FOUND"))
        self.assertEqual(self.http("GET", "/nope")[0], 404)
        self.assertEqual(self.http("POST", "/tables/users/items/u1", {"attributes": {}})[0], 405)

    # --- compound keys ---
    def test_compound_key_shapes(self):
        self.table(ORDERS)
        self.assertEqual(self.http("PUT", "/tables/orders/items/c1/7", {"attributes": {"total": 3}})[0], 201)
        self.assertEqual(self.http("GET", "/tables/orders/items/c1/7.0")[1]["key"], {"customer": "c1", "order_no": 7})
        self.assertEqual(self.http("PUT", "/tables/orders/items/c1", {"attributes": {}})[0], 400)
        self.assertEqual(self.http("GET", "/tables/orders/items/c1/seven")[0], 400)

    def test_partition_query_in_sort_order(self):
        self.table(ORDERS)
        for n in (10, 2, 33):
            self.http("PUT", f"/tables/orders/items/c1/{n}", {"attributes": {"n": n}})
        self.http("PUT", "/tables/orders/items/c2/1", {"attributes": {"n": 1}})
        status, body, _ = self.http("GET", "/tables/orders/partitions/c1")
        self.assertEqual(status, 200)
        self.assertEqual([i["key"]["order_no"] for i in body["items"]], [2, 10, 33])
        body = self.http("GET", "/tables/orders/partitions/c1?limit=2")[1]
        self.assertEqual(len(body["items"]), 2)

    # --- misc ---
    def test_health_reports_version(self):
        body = self.http("GET", "/health")[1]
        self.assertEqual((body["status"], body["role"], body["version"]), ("ok", "coordinator", "test"))
        self.assertIn("python_version", body)

    def test_many_requests_on_one_connection(self):
        self.table()
        for i in range(200):
            self.assertEqual(self.http("PUT", f"/tables/users/items/k{i}", {"attributes": {"i": i}})[0], 201)
        for i in range(200):
            self.assertEqual(self.http("GET", f"/tables/users/items/k{i}")[1]["attributes"]["i"], i)


class SingleMode(ApiScenarios, unittest.TestCase):
    def setUp(self):
        self.coord = start_coordinator("single")
        self.http = Http(self.coord.url)

    def tearDown(self):
        self.http.close()
        self.coord.stop()

    def test_cluster_endpoints_in_single_mode(self):
        status, body, _ = self.http("POST", "/cluster/shards", {"shard_id": "s", "url": "http://127.0.0.1:1"})
        self.assertEqual((status, body["error"]["code"]), (409, "SINGLE_MODE"))
        self.assertEqual(self.http("GET", "/cluster/shards")[1]["shards"], [])

    def test_writes_carry_versions(self):
        self.table()
        _, _, h1 = self.http("PUT", "/tables/users/items/a", {"attributes": {}})
        _, _, h2 = self.http("PUT", "/tables/users/items/a", {"attributes": {"x": 1}})
        _, _, h3 = self.http("GET", "/tables/users/items/a")
        self.assertEqual((int(h1["X-Kv-Version"]), int(h2["X-Kv-Version"]), int(h3["X-Kv-Version"])), (1, 2, 2))


class ClusterBase(unittest.TestCase):
    """A coordinator and two shards of three replicas, data in a temp directory."""
    SHARDS = ("shard-a", "shard-b")

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="kv-test-")
        self.client = CountingClient()
        self.coord = start_coordinator("sharded", client=self.client)
        self.sets = {s: ReplicaSet(s, self.coord.url, self.dir) for s in self.SHARDS}
        self.assertTrue(wait_until(lambda: registered(self.coord, len(self.SHARDS))), "replicas did not register")
        self.http = Http(self.coord.url)

    def tearDown(self):
        self.http.close()
        for rs in self.sets.values():
            rs.stop_all()
        self.coord.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def key_on(self, shard_id: str, table: str = "users", start: int = 0) -> str:
        i = start
        while self.coord.app.registry.owner(routing_key(table, f"k{i}")).shard_id != shard_id:
            i += 1
        return f"k{i}"

    def versions(self, shard_id: str) -> Dict[str, int]:
        return {rid: r.app.log.last_version for rid, r in self.sets[shard_id].nodes.items()}


class ReplicatedMode(ApiScenarios, ClusterBase):
    pass


class CountingClient(ShardClient):
    def __init__(self):
        super().__init__()
        self.calls = Counter()
        self._lock = threading.Lock()

    def call(self, name, url, op, args, timeout=None):
        with self._lock:
            self.calls[(name, op)] += 1
        return super().call(name, url, op, args, timeout)


class CatalogPersistence(unittest.TestCase):
    def test_tables_survive_restart(self):
        with tempfile.TemporaryDirectory() as d:
            c = start_coordinator("single", state_dir=d)
            Http(c.url)("POST", "/tables", USERS)
            c.stop()
            c2 = start_coordinator("single", state_dir=d)
            try:
                self.assertEqual(Http(c2.url)("GET", "/tables")[1], {"tables": [USERS]})
            finally:
                c2.stop()


NUMS = {"name": "nums", "partition_key": {"name": "n", "type": "N"}}


class Routing(ClusterBase):
    """M2 behaviour that must still hold with replica sets."""

    def setUp(self):
        super().setUp()
        self.http("POST", "/tables", USERS)

    def test_data_lands_on_owning_shard_only(self):
        for i in range(600):
            self.assertEqual(self.http("PUT", f"/tables/users/items/user{i}", {"attributes": {"i": i}})[0], 201)
        counts = Counter()
        for i in range(600):
            owner = self.http("GET", f"/cluster/route?table=users&pk=user{i}")[1]["shard_id"]
            other = "shard-b" if owner == "shard-a" else "shard-a"
            for rid in self.sets[owner].nodes:
                self.assertIsNotNone(self.sets[owner].node(rid).storage.lookup("users", f"user{i}", None)[0])
            for rid in self.sets[other].nodes:
                self.assertIsNone(self.sets[other].node(rid).storage.lookup("users", f"user{i}", None)[0])
            counts[owner] += 1
        share = self.coord.app.registry.ring().ownership()["shard-a"]
        self.assertAlmostEqual(counts["shard-a"] / 600, share, delta=0.07)

    def test_partition_stays_on_one_shard(self):
        self.http("POST", "/tables", {"name": "orders", "partition_key": {"name": "c", "type": "S"},
                                      "sort_key": {"name": "n", "type": "N"}})
        for n in range(30):
            self.http("PUT", f"/tables/orders/items/c1/{n}", {"attributes": {}})
        held = {s: len(rs.leader.storage.partition("orders", "c1")[0]) for s, rs in self.sets.items()}
        self.assertEqual(sorted(held.values()), [0, 30])
        items = self.http("GET", "/tables/orders/partitions/c1?limit=5")[1]["items"]
        self.assertEqual([i["key"]["n"] for i in items], [0, 1, 2, 3, 4])

    def test_equivalent_numbers_address_same_item(self):
        self.http("POST", "/tables", NUMS)
        self.http("PUT", "/tables/nums/items/10", {"attributes": {"v": 1}})
        status, body, _ = self.http("GET", "/tables/nums/items/10.0")
        self.assertEqual((status, body["key"]), (200, {"n": 10}))

    def test_heartbeat_is_idempotent_and_validated(self):
        version = self.coord.app.registry.ring().version
        a1 = self.sets["shard-a"].nodes["shard-a-1"].url
        status, body, _ = self.http("POST", "/cluster/shards", {"shard_id": "shard-a", "replica_id": "shard-a-1",
                                                                "role": "leader", "url": a1})
        self.assertEqual((status, body["ring_version"], body["replicas"]), (200, version, 3))
        for bad in ({"shard_id": "Shard A", "url": "http://x:1"}, {"shard_id": "s1", "url": "ftp://x"},
                    {"shard_id": "s1"}, {"shard_id": "shard-a", "replica_id": "shard-a-4", "role": "follower",
                                         "url": "http://127.0.0.1:9"},
                    {"shard_id": "shard-a", "replica_id": "shard-b-2", "role": "follower", "url": "http://127.0.0.1:9"}):
            self.assertEqual(self.http("POST", "/cluster/shards", bad)[0], 400, bad)
        status, body, _ = self.http("POST", "/cluster/shards", {"shard_id": "shard-a", "replica_id": "shard-a-2",
                                                                "role": "leader", "url": "http://127.0.0.1:9"})
        self.assertEqual((status, body["error"]["code"]), (409, "LEADER_CONFLICT"))

    def test_ring_and_shards_endpoints(self):
        ring = self.http("GET", "/cluster/ring")[1]
        self.assertEqual((ring["vnodes"], ring["positions"], ring["hash"]), (128, 256, "blake2b-64"))
        shards = self.http("GET", "/cluster/shards")[1]["shards"]
        self.assertEqual([(s["state"], s["replicas_up"], s["leader"]) for s in shards],
                         [("up", 3, "shard-a-1"), ("up", 3, "shard-b-1")])
        route = self.http("GET", "/cluster/route?table=users&pk=x")[1]
        self.assertEqual(len(route["replicas"]), 3)


class Replication(ClusterBase):
    def setUp(self):
        super().setUp()
        self.http("POST", "/tables", USERS)

    def put(self, key, attrs=None):
        return self.http("PUT", f"/tables/users/items/{key}", {"attributes": attrs or {"v": key}})

    def test_write_goes_to_leader_and_reaches_every_follower(self):
        key = self.key_on("shard-a")
        self.client.calls.clear()
        status, _, h = self.put(key)
        self.assertEqual(status, 201)
        self.assertEqual({k: v for k, v in self.client.calls.items() if k[1] == "put"}, {("shard-a-1", "put"): 1})
        version = int(h["X-Kv-Version"])
        rs = self.sets["shard-a"]
        # acknowledged = on the leader and at least W-1 = 1 follower
        on = [rid for rid in rs.nodes if rs.node(rid).storage.lookup("users", key, None)[0] is not None]
        self.assertIn("shard-a-1", on)
        self.assertGreaterEqual(len(on), 2)
        self.assertTrue(wait_until(lambda: set(self.versions("shard-a").values()) == {version}))
        self.assertEqual(self.versions("shard-b"), {"shard-b-1": 0, "shard-b-2": 0, "shard-b-3": 0})

    def test_follower_refuses_writes(self):
        f = self.sets["shard-a"].nodes["shard-a-2"]
        st, body, _ = Http(f.url)("POST", "/internal/put", {"table": "users", "pk": "x", "key": {"id": "x"},
                                                           "attributes": {}})
        self.assertEqual((st, body["error"]["code"]), (421, "NOT_LEADER"))

    def test_reads_are_spread_over_all_replicas(self):
        key = self.key_on("shard-a")
        self.put(key)
        self.client.calls.clear()
        for _ in range(300):
            self.assertEqual(self.http("GET", f"/tables/users/items/{key}")[0], 200)
        asked = Counter({rid: n for (rid, op), n in self.client.calls.items() if op == "get"})
        self.assertEqual(sum(asked.values()), 600)             # R = 2 per read
        for rid in ("shard-a-1", "shard-a-2", "shard-a-3"):
            self.assertAlmostEqual(asked[rid], 200, delta=30, msg=asked)

    def test_lagging_follower_does_not_hide_the_latest_write(self):
        key = self.key_on("shard-a")
        self.put(key, {"v": 1})
        rs = self.sets["shard-a"]
        self.assertTrue(wait_until(lambda: len(set(self.versions("shard-a").values())) == 1))
        rs.stop("shard-a-3")                                   # shard-a-3 keeps v1
        self.put(key, {"v": 2})
        for _ in range(30):                                    # every pair of replicas includes a fresh one
            self.assertEqual(self.http("GET", f"/tables/users/items/{key}")[1]["attributes"], {"v": 2})
        rs.start("shard-a-3")

    def test_delete_is_a_tombstone_that_beats_old_copies(self):
        key = self.key_on("shard-a")
        self.put(key)
        rs = self.sets["shard-a"]
        self.assertTrue(wait_until(lambda: len(set(self.versions("shard-a").values())) == 1))
        rs.stop("shard-a-3")
        self.assertEqual(self.http("DELETE", f"/tables/users/items/{key}")[0], 204)
        rs.start("shard-a-3")
        for _ in range(10):
            self.assertEqual(self.http("GET", f"/tables/users/items/{key}")[0], 404)
            self.assertEqual(self.http("HEAD", f"/tables/users/items/{key}")[0], 404)

    def test_one_follower_down_reads_and_writes_work_quickly(self):
        rs = self.sets["shard-a"]
        rs.stop("shard-a-2")
        keys = [self.key_on("shard-a", start=i * 50) for i in range(5)]
        t0 = time.time()
        for k in keys:
            self.assertEqual(self.put(k)[0] in (200, 201), True)
        for _ in range(4):
            for k in keys:
                self.assertEqual(self.http("GET", f"/tables/users/items/{k}")[0], 200)
        self.assertLess(time.time() - t0, 3.0)                 # no client timeouts on the way

    def test_both_followers_down_write_is_unconfirmed_and_reads_refused(self):
        rs = self.sets["shard-a"]
        key = self.key_on("shard-a")
        rs.stop("shard-a-2")
        rs.stop("shard-a-3")
        st, body, _ = self.put(key)
        self.assertEqual((st, body["error"]["code"]), (503, "WRITE_NOT_CONFIRMED"))
        v = body["error"]["version"]
        self.assertEqual(rs.leader.log.last_version, v)          # kept in the leader's log: outcome unknown
        st, body, _ = self.http("GET", f"/tables/users/items/{key}")
        self.assertEqual((st, body["error"]["code"]), (503, "QUORUM_NOT_REACHED"))
        other = self.key_on("shard-b")
        self.assertEqual(self.put(other)[0], 201)                # the other shard is not affected
        rs.start("shard-a-2")                                    # back: the write appears (it was in the log)
        self.assertTrue(wait_until(lambda: rs.node("shard-a-2").log.last_version == v))
        self.assertEqual(self.http("GET", f"/tables/users/items/{key}")[0], 200)

    def test_leader_down_writes_refused_reads_work(self):
        key = self.key_on("shard-a")
        self.put(key)
        rs = self.sets["shard-a"]
        self.assertTrue(wait_until(lambda: len(set(self.versions("shard-a").values())) == 1))
        rs.stop("shard-a-1")
        self.assertEqual(self.http("GET", f"/tables/users/items/{key}")[0], 200)
        st, body, _ = self.put(key, {"v": "new"})
        self.assertEqual((st, body["error"]["code"]), (503, "REPLICA_UNAVAILABLE"))

    def test_restarted_follower_receives_only_what_it_missed(self):
        rs = self.sets["shard-a"]
        for i in range(20):
            self.put(self.key_on("shard-a", start=i * 10))
        self.assertTrue(wait_until(lambda: len(set(self.versions("shard-a").values())) == 1))
        before = rs.leader.log.last_version
        rs.stop("shard-a-3")
        for i in range(20, 50):
            self.put(self.key_on("shard-a", start=i * 10))
        after = rs.leader.log.last_version
        node = rs.start("shard-a-3").app
        self.assertTrue(wait_until(lambda: node.log.last_version == after))
        self.assertEqual(node.entries_received, after - before)
        self.assertTrue(wait_until(lambda: registered(self.coord, 2)))

    def test_follower_that_lost_its_disk_catches_up_before_registering(self):
        rs = self.sets["shard-a"]
        for i in range(30):
            self.put(self.key_on("shard-a", start=i * 10))
        last = rs.leader.log.last_version
        rs.stop("shard-a-2")
        shutil.rmtree(rs.dir("shard-a-2"))
        self.http("DELETE", "/cluster/shards/shard-a/replicas/shard-a-2")
        node = rs.start("shard-a-2").app
        self.assertTrue(wait_until(lambda: node.ready))
        self.assertGreaterEqual(node.log.last_version, last)
        self.assertEqual(node.log.log_id, rs.leader.log.log_id)
        self.assertTrue(wait_until(lambda: registered(self.coord, 2)))

    def test_leader_with_a_new_history_is_refused_by_followers(self):
        rs = self.sets["shard-a"]
        for i in range(5):
            self.put(self.key_on("shard-a", start=i * 10))
        self.assertTrue(wait_until(lambda: len(set(self.versions("shard-a").values())) == 1))
        follower_versions = self.versions("shard-a")
        rs.stop("shard-a-1")
        shutil.rmtree(rs.dir("shard-a-1"))                       # the leader lost its disk
        rs.start("shard-a-1")
        key = self.key_on("shard-a", start=500)
        st, body, _ = self.put(key)
        self.assertEqual((st, body["error"]["code"]), (503, "WRITE_NOT_CONFIRMED"))
        time.sleep(0.3)
        for rid in ("shard-a-2", "shard-a-3"):                   # nothing copied over the old history
            self.assertEqual(rs.node(rid).log.last_version, follower_versions[rid])
            self.assertIn("log mismatch", rs.node(rid).last_fetch_error or "")
        old = self.key_on("shard-a")
        self.assertEqual(self.http("GET", f"/tables/users/items/{old}")[0], 200)   # followers still serve it

    def test_every_node_restarted_data_survives(self):
        keys = [f"p{i}" for i in range(60)]
        for k in keys:
            self.put(k, {"v": k})
        self.assertTrue(wait_until(lambda: all(len(set(self.versions(s).values())) == 1 for s in self.SHARDS)))
        for rs in self.sets.values():
            rs.stop_all()
        port = self.coord.port
        self.coord.stop()
        self.coord = start_coordinator("sharded", client=self.client, port=port)
        for rs in self.sets.values():
            for rid in sorted(rs.ports):
                rs.start(rid)
        self.assertTrue(wait_until(lambda: registered(self.coord, 2)))
        self.http.close()
        self.http = Http(self.coord.url)
        self.http("POST", "/tables", USERS)                      # the catalog had no state dir in this test
        for k in keys:
            st, body, _ = self.http("GET", f"/tables/users/items/{k}")
            self.assertEqual((st, body["attributes"]), (200, {"v": k}))

    def test_drop_table_wins_over_lagging_copies(self):
        key = self.key_on("shard-a")
        self.put(key)
        self.assertTrue(wait_until(lambda: len(set(self.versions("shard-a").values())) == 1))
        rs = self.sets["shard-a"]
        rs.stop("shard-a-3")
        self.assertEqual(self.http("DELETE", "/tables/users")[0], 204)
        rs.start("shard-a-3")
        self.http("POST", "/tables", USERS)
        for _ in range(6):
            self.assertEqual(self.http("GET", f"/tables/users/items/{key}")[0], 404)

    def test_divergence_endpoint(self):
        for i in range(40):
            self.put(f"d{i}")
        self.assertTrue(wait_until(lambda: all(len(set(self.versions(s).values())) == 1 for s in self.SHARDS)))
        body = self.http("GET", "/cluster/shards/shard-a/divergence")[1]
        self.assertEqual({r: v["equal"] for r, v in body["replicas"].items()}, {"shard-a-2": True, "shard-a-3": True})
        # change one replica behind the log's back: the walk finds exactly that key
        f = self.sets["shard-a"].node("shard-a-3")
        k = next(f"d{i}" for i in range(40) if self.coord.app.registry.owner(routing_key("users", f"d{i}")).shard_id == "shard-a")
        f.storage.apply({"v": f.storage.last_version + 1, "op": "del", "t": "users", "pk": k, "sk": None})
        body = self.http("GET", "/cluster/shards/shard-a/divergence")[1]
        r = body["replicas"]["shard-a-3"]
        self.assertFalse(r["equal"])
        self.assertEqual([x["pk"] for x in r["keys"]], [k])
        self.assertTrue(body["replicas"]["shard-a-2"]["equal"])


class WeakQuorum(unittest.TestCase):
    """What R + W > N prevents: with W=1, R=1 a read can miss a confirmed write."""

    def test_stale_read_possible_with_r1_w1(self):
        d = tempfile.mkdtemp()
        weak = QuorumSettings(3, 1, 1, allow_weak=True)
        coord = start_coordinator("sharded", settings=weak)
        rs = ReplicaSet("shard-a", coord.url, d, settings=weak)
        try:
            self.assertTrue(wait_until(lambda: registered(coord, 1)))
            http = Http(coord.url)
            http("POST", "/tables", USERS)
            http("PUT", "/tables/users/items/k", {"attributes": {"v": 1}})
            self.assertTrue(wait_until(lambda: rs.node("shard-a-3").log.last_version == 1))
            # shard-a-3 keeps serving reads but can no longer reach its leader: it stays at v1
            rs.stop("shard-a-3")
            lagging = ReplicaNode("shard-a", "shard-a-3", "follower", rs.dir("shard-a-3"), "", coord.url,
                                  "http://127.0.0.1:9", weak, "test", 0.2, 0.5, poll_wait=0.2)
            running = Running(lagging.router, lagging, rs.ports["shard-a-3"])
            lagging.advertise_url = running.url
            lagging.start()
            rs.nodes["shard-a-3"] = running
            rs.stop("shard-a-2")
            http("PUT", "/tables/users/items/k", {"attributes": {"v": 2}})       # W=1: the leader alone confirms
            seen = Counter(json.dumps(http("GET", "/tables/users/items/k")[1]["attributes"]) for _ in range(20))
            self.assertIn('{"v": 1}', seen)                                       # a stale read happened
            http.close()
        finally:
            rs.stop_all()
            coord.stop()
            shutil.rmtree(d, ignore_errors=True)


class NoShards(unittest.TestCase):
    def test_503_no_shards(self):
        coord = start_coordinator("sharded")
        try:
            http = Http(coord.url)
            http("POST", "/tables", USERS)
            status, body, _ = http("PUT", "/tables/users/items/u1", {"attributes": {}})
            self.assertEqual((status, body["error"]["code"]), (503, "NO_SHARDS"))
            http.close()
        finally:
            coord.stop()


@unittest.skipIf(yaml is None, "PyYAML not installed")
class OpenApiMatchesRoutes(unittest.TestCase):
    def test_every_route_documented(self):
        spec = yaml.safe_load(open(SPEC))
        self.assertTrue(spec["openapi"].startswith("3."))
        documented = {(m.upper(), path) for path, ops in spec["paths"].items()
                      for m in ops if m in ("get", "put", "post", "patch", "delete", "head")}
        d = tempfile.mkdtemp()
        try:
            node = ReplicaNode("s", "s-1", "leader", d, "", None)
            served = set(Coordinator("sharded").router.routes()) | set(node.router.routes())
            node.stop()
        finally:
            shutil.rmtree(d, ignore_errors=True)
        norm = lambda p: re.sub(r"\{[^}]+\}", "{}", p)  # noqa: E731
        missing = {(m, p) for m, p in served if (m, norm(p)) not in {(dm, norm(dp)) for dm, dp in documented}}
        self.assertEqual(missing, set())


if __name__ == "__main__":
    unittest.main()
