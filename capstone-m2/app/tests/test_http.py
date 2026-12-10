"""HTTP tests: real servers on free local ports, in-process.

- kv-api scenarios, run against single mode and against a coordinator with two shards;
- shard-routing scenarios: placement on the owning shard, registration, failures;
- every served route is documented in api/openapi.yaml (needs PyYAML, skipped without it).
"""
import http.client
import json
import os
import re
import tempfile
import threading
import time
import unittest
from collections import Counter
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

from kvstore.client import ShardClient
from kvstore.coordinator import Coordinator
from kvstore.httpserver import serve
from kvstore.shard import ShardNode
from kvstore.tables import routing_key

try:
    import yaml
except ImportError:  # PyYAML is a dev-only dependency (CI installs it)
    yaml = None

SPEC = os.path.join(os.path.dirname(__file__), "..", "..", "api", "openapi.yaml")


class Running:
    def __init__(self, router, app=None) -> None:
        self.app = app
        self.server = serve("127.0.0.1", 0, router)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        if isinstance(self.app, ShardNode):
            self.app.stop()
        self.server.stop()


def start_coordinator(mode: str = "single", state_dir: Optional[str] = None, heartbeat: float = 0.2,
                      vnodes: int = 128, port: int = 0, client=None) -> Running:
    app = Coordinator(mode, vnodes, state_dir, "test", heartbeat, client)
    if port:
        # restart on a fixed port (coordinator restart test)
        r = Running.__new__(Running)
        r.app = app
        r.server = serve("127.0.0.1", port, app.router)
        r.port, r.url = port, f"http://127.0.0.1:{port}"
        r.thread = threading.Thread(target=r.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        r.thread.start()
        return r
    return Running(app.router, app)


def start_shard(shard_id: str, coordinator_url: Optional[str], heartbeat: float = 0.2) -> Running:
    node = ShardNode(shard_id, "", coordinator_url, "test", heartbeat)
    running = Running(node.router, node)
    node.advertise_url = running.url  # known only after binding to a free port
    node.start_heartbeat()
    return running


def wait_until(predicate, timeout: float = 5.0, interval: float = 0.05) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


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


class ShardedMode(ApiScenarios, unittest.TestCase):
    def setUp(self):
        self.coord = start_coordinator("sharded")
        self.shards = [start_shard(s, self.coord.url) for s in ("shard-a", "shard-b")]
        self.assertTrue(wait_until(lambda: len(self.coord.app.registry.shards()) == 2))
        self.http = Http(self.coord.url)

    def tearDown(self):
        self.http.close()
        for s in self.shards:
            s.stop()
        self.coord.stop()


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


class CountingClient(ShardClient):
    def __init__(self):
        super().__init__()
        self.calls = Counter()
        self._lock = threading.Lock()

    def call(self, shard_id, url, op, args):
        with self._lock:
            self.calls[(shard_id, op)] += 1
        return super().call(shard_id, url, op, args)


class Cluster(unittest.TestCase):
    def setUp(self):
        self.client = CountingClient()
        self.coord = start_coordinator("sharded", client=self.client)
        self.shards = {s: start_shard(s, self.coord.url) for s in ("shard-a", "shard-b")}
        self.assertTrue(wait_until(lambda: len(self.coord.app.registry.shards()) == 2))
        self.http = Http(self.coord.url)
        self.http("POST", "/tables", USERS)

    def tearDown(self):
        self.http.close()
        for s in self.shards.values():
            s.stop()
        self.coord.stop()

    def storage_of(self, shard_id):
        return self.shards[shard_id].app.storage

    def test_data_lands_on_owning_shard_only(self):
        for i in range(1000):
            self.assertEqual(self.http("PUT", f"/tables/users/items/user{i}", {"attributes": {"i": i}})[0], 201)
        counts = Counter()
        for i in range(1000):
            owner = self.http("GET", f"/cluster/route?table=users&pk=user{i}")[1]["shard_id"]
            other = "shard-b" if owner == "shard-a" else "shard-a"
            self.assertIsNotNone(self.storage_of(owner).get("users", f"user{i}", None))
            self.assertIsNone(self.storage_of(other).get("users", f"user{i}", None))
            counts[owner] += 1
        self.assertEqual(set(counts), {"shard-a", "shard-b"})
        # ring ownership predicts the split (ADR 0005)
        share = self.coord.app.registry.ring().ownership()["shard-a"]
        self.assertAlmostEqual(counts["shard-a"] / 1000, share, delta=0.06)

    def test_reads_ask_only_the_owner(self):
        self.http("PUT", "/tables/users/items/k1", {"attributes": {}})
        owner = self.coord.app.registry.owner(routing_key("users", "k1")).shard_id
        self.client.calls.clear()
        for _ in range(5):
            self.assertEqual(self.http("GET", "/tables/users/items/k1")[0], 200)
        self.assertEqual(self.client.calls, Counter({(owner, "get"): 5}))

    def test_partition_stays_on_one_shard(self):
        self.http("POST", "/tables", {"name": "orders", "partition_key": {"name": "c", "type": "S"},
                                      "sort_key": {"name": "n", "type": "N"}})
        for n in range(50):
            self.http("PUT", f"/tables/orders/items/c1/{n}", {"attributes": {}})
        held = {s: len(self.storage_of(s).query("orders", "c1", 1000)) for s in self.shards}
        self.assertEqual(sorted(held.values()), [0, 50])

    def test_equivalent_numbers_address_same_item(self):
        self.http("POST", "/tables", NUMS)
        self.http("PUT", "/tables/nums/items/10", {"attributes": {"v": 1}})
        status, body, _ = self.http("GET", "/tables/nums/items/10.0")
        self.assertEqual((status, body["key"]), (200, {"n": 10}))

    def test_heartbeat_is_idempotent(self):
        version = self.coord.app.registry.ring().version
        url = self.shards["shard-a"].url
        status, body, _ = self.http("POST", "/cluster/shards", {"shard_id": "shard-a", "url": url})
        self.assertEqual((status, body["ring_version"]), (200, version))
        status, body, _ = self.http("POST", "/cluster/shards", {"shard_id": "shard-z", "url": "http://127.0.0.1:9"})
        self.assertEqual((status, body["ring_version"]), (201, version + 1))

    def test_registration_validation(self):
        for bad in ({"shard_id": "Shard A", "url": "http://x:1"}, {"shard_id": "s1", "url": "ftp://x"},
                    {"shard_id": "s1"}):
            self.assertEqual(self.http("POST", "/cluster/shards", bad)[0], 400, bad)

    def test_shard_down_gives_503_for_its_keys_only(self):
        keys = {s: None for s in self.shards}
        i = 0
        while None in keys.values():
            owner = self.coord.app.registry.owner(routing_key("users", f"k{i}")).shard_id
            if keys[owner] is None:
                keys[owner] = f"k{i}"
                self.http("PUT", f"/tables/users/items/k{i}", {"attributes": {}})
            i += 1
        self.shards["shard-b"].stop()
        status, body, _ = self.http("GET", f"/tables/users/items/{keys['shard-b']}")
        self.assertEqual((status, body["error"]["code"], body["error"]["shard_id"]),
                         (503, "SHARD_UNAVAILABLE", "shard-b"))
        self.assertEqual(self.http("GET", f"/tables/users/items/{keys['shard-a']}")[0], 200)
        # deleting a table needs every shard; the definition stays
        self.assertEqual(self.http("DELETE", "/tables/users")[0], 503)
        self.assertEqual(self.http("GET", "/tables/users")[0], 200)

    def test_explicit_removal_reroutes(self):
        self.assertEqual(self.http("DELETE", "/cluster/shards/shard-b")[0], 204)
        self.shards["shard-b"].app.stop()  # stop its heartbeat, or it would rejoin
        for i in range(50):
            self.http("PUT", f"/tables/users/items/r{i}", {"attributes": {}})
        self.assertEqual(self.storage_of("shard-b").stats().get("users", 0), 0)
        self.assertEqual(self.storage_of("shard-a").stats()["users"], 50)
        self.assertEqual(self.http("DELETE", "/cluster/shards/shard-b")[0], 404)

    def test_ring_and_shards_endpoints(self):
        ring = self.http("GET", "/cluster/ring")[1]
        self.assertEqual((ring["vnodes"], ring["positions"], ring["hash"]), (128, 256, "blake2b-64"))
        self.assertAlmostEqual(sum(ring["ownership"].values()), 1.0, places=3)
        shards = self.http("GET", "/cluster/shards")[1]["shards"]
        self.assertEqual([s["state"] for s in shards], ["up", "up"])


class CoordinatorRestart(unittest.TestCase):
    def test_shards_register_again(self):
        coord = start_coordinator("sharded")
        port = coord.port
        shards = [start_shard(s, coord.url) for s in ("shard-a", "shard-b")]
        try:
            self.assertTrue(wait_until(lambda: len(coord.app.registry.shards()) == 2))
            coord.stop()
            coord = start_coordinator("sharded", port=port)
            self.assertTrue(wait_until(lambda: len(coord.app.registry.shards()) == 2, timeout=2.0),
                            "shards did not re-register within the timeout")
        finally:
            for s in shards:
                s.stop()
            coord.stop()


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


class StaleConnectionRetry(unittest.TestCase):
    def test_retry_after_shard_restart(self):
        """A pooled connection broken by a shard restart is retried once on a new connection."""
        coord = start_coordinator("sharded")
        shard = start_shard("shard-a", coord.url)
        try:
            self.assertTrue(wait_until(lambda: len(coord.app.registry.shards()) == 1))
            http = Http(coord.url)
            http("POST", "/tables", USERS)
            self.assertEqual(http("PUT", "/tables/users/items/a", {"attributes": {}})[0], 201)
            port = shard.port
            shard.stop()  # closes the connection the coordinator thread had pooled
            from kvstore.httpserver import serve
            node = shard.app
            server = serve("127.0.0.1", port, node.router)
            t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            t.start()
            try:
                self.assertEqual(http("GET", "/tables/users/items/a")[0], 200)
            finally:
                server.stop()
            http.close()
        finally:
            coord.stop()


try:
    import yaml
except ImportError:  # PyYAML is a dev-only dependency (CI installs it)
    yaml = None


@unittest.skipIf(yaml is None, "PyYAML not installed")
class OpenApiMatchesRoutes(unittest.TestCase):
    def test_every_route_documented(self):
        spec = yaml.safe_load(open(SPEC))
        self.assertTrue(spec["openapi"].startswith("3."))
        documented = {(m.upper(), path) for path, ops in spec["paths"].items()
                      for m in ops if m in ("get", "put", "post", "patch", "delete", "head")}
        served = set(Coordinator("sharded").router.routes()) | set(ShardNode("s", "", None).router.routes())
        # route templates use the same {name} placeholders; only the names may differ
        norm = lambda p: re.sub(r"\{[^}]+\}", "{}", p)  # noqa: E731
        missing = {(m, p) for m, p in served if (m, norm(p)) not in {(dm, norm(dp)) for dm, dp in documented}}
        self.assertEqual(missing, set())


if __name__ == "__main__":
    unittest.main()
