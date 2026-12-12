"""M4 tests: metrics and percentiles, trace IDs and JSON logs, HLC and
Last-Write-Wins, agent access, the monitor's metric data, the agent gateway and
the MCP server (ADRs 0013 to 0018)."""
import io
import json
import logging
import os
import shutil
import sys
import tempfile
import time
import unittest

from kvstore import obs
from kvstore.agent import AgentPolicy, key_hash
from kvstore.gateway import Gateway, TokenBucket
from kvstore.httpserver import ValidationError
from kvstore.monitor import build
from kvstore.storage import HLC, MAX_FUTURE_MS, Storage, plan_write

from test_http import ClusterBase, Http, Running, start_coordinator, wait_until  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "mcp"))
import kvstore_mcp  # noqa: E402

KEY = "test-agent-key"
NOTES = {"name": "agent_notes", "partition_key": {"name": "note_id", "type": "S"}}
USERS = {"name": "users", "partition_key": {"name": "id", "type": "S"}}


# ---------------------------------------------------------------- metrics
class Percentiles(unittest.TestCase):
    def test_empty(self):
        self.assertIsNone(obs.percentile([0] * (len(obs.BUCKETS_MS) + 1), 0.99))

    def test_interpolates_inside_the_bucket(self):
        h = obs.Histogram()
        for _ in range(100):
            h.observe(8.0)                   # bucket (7, 10]
        self.assertTrue(7.0 < obs.percentile(h.counts, 0.5) <= 10.0)
        self.assertTrue(7.0 < obs.percentile(h.counts, 0.99) <= 10.0)

    def test_tail(self):
        h = obs.Histogram()
        for _ in range(99):
            h.observe(1.5)
        h.observe(400.0)                     # one slow request in 100
        self.assertLessEqual(obs.percentile(h.counts, 0.5), 2.0)
        self.assertLessEqual(obs.percentile(h.counts, 0.99), 2.0)   # the 99th of 100 is still fast
        h.observe(400.0)
        self.assertGreater(obs.percentile(h.counts, 0.99), 300.0)

    def test_open_bucket_reports_lower_bound(self):
        h = obs.Histogram()
        h.observe(99999.0)
        self.assertEqual(obs.percentile(h.counts, 0.99), obs.BUCKETS_MS[-1])


class Deltas(unittest.TestCase):
    def test_difference_between_snapshots(self):
        m = obs.Metrics()
        m.observe("get", 200, 0.002)
        a = m.snapshot()
        m.observe("get", 200, 0.004)
        m.observe("get", 503, 0.5)
        d = obs.delta(a, m.snapshot())
        self.assertEqual(sorted((r["status"], r["count"]) for r in d["requests"]), [(200, 1), (503, 1)])
        self.assertEqual(d["latency"]["get"]["count"], 2)

    def test_restart_counts_whole_snapshot_never_negative(self):
        m1 = obs.Metrics()
        for _ in range(10):
            m1.observe("put", 200, 0.001)
        m2 = obs.Metrics()                   # the process restarted: new instance id
        m2.observe("put", 200, 0.001)
        d = obs.delta(m1.snapshot(), m2.snapshot())
        self.assertEqual(d["requests"], [{"op": "put", "status": 200, "count": 1}])


# ---------------------------------------------------------------- logs and trace IDs
class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []
        self.setFormatter(obs.JsonFormatter())

    def emit(self, record):
        self.lines.append(json.loads(self.format(record)))


class TraceIds(unittest.TestCase):
    def test_validation(self):
        self.assertTrue(obs.valid_trace_id("readme-read-1"))
        self.assertFalse(obs.valid_trace_id("has space"))
        self.assertFalse(obs.valid_trace_id("x" * 65))
        self.assertFalse(obs.valid_trace_id(None))

    def test_json_line_has_trace_and_fields(self):
        cap = Capture()
        lg = logging.getLogger("kvstore.test")
        lg.addHandler(cap)
        lg.setLevel(logging.INFO)
        try:
            obs.set_trace("abc123")
            lg.info("hello", extra={"kind": "request", "status": 200})
        finally:
            obs.set_trace(None)
            lg.removeHandler(cap)
        line = cap.lines[0]
        self.assertEqual((line["trace_id"], line["kind"], line["status"], line["msg"]), ("abc123", "request", 200, "hello"))


class TracingAcrossNodes(ClusterBase):
    def test_trace_id_reaches_the_replicas_and_comes_back(self):
        cap = Capture()
        for name in ("kvstore.access", "kvstore.calls"):
            logging.getLogger(name).addHandler(cap)
            logging.getLogger(name).setLevel(logging.INFO)
        try:
            self.http("POST", "/tables", USERS)
            st, _, h = self.http("PUT", "/tables/users/items/k1", {"attributes": {"a": 1}}, {"X-Trace-Id": "t-put-1"})
            self.assertEqual((st, h.get("X-Trace-Id")), (201, "t-put-1"))
            st, _, h = self.http("GET", "/tables/users/items/k1", None, {"X-Trace-Id": "t-get-1"})
            self.assertEqual((st, h.get("X-Trace-Id")), (200, "t-get-1"))
            st, _, h = self.http("GET", "/tables/users/items/k1", None, {"X-Trace-Id": "bad id with spaces"})
            self.assertNotEqual(h.get("X-Trace-Id"), "bad id with spaces")   # replaced by a new one
        finally:
            for name in ("kvstore.access", "kvstore.calls"):
                logging.getLogger(name).removeHandler(cap)
        get_lines = [l for l in cap.lines if l.get("trace_id") == "t-get-1"]
        served_internal = [l for l in get_lines if l.get("kind") == "request" and l["path"] == "/internal/get"]
        calls = [l for l in get_lines if l.get("kind") == "call"]
        self.assertEqual(len(served_internal), 2, get_lines)   # R = 2 replicas served it, with the same trace ID
        self.assertGreaterEqual(len(calls), 2)
        put_lines = [l["kind"] for l in cap.lines if l.get("trace_id") == "t-put-1" and l.get("path") == "/internal/put"]
        self.assertEqual(sorted(put_lines), ["call", "request"])   # the coordinator's call and the leader's line


# ---------------------------------------------------------------- HLC and LWW
def put(s, hlc, pk, value, client_ts=None, op="put"):
    args = {"table": "t", "pk": pk, "sk": None, "key": {"id": pk}, "attributes": {"v": value}, "client_ts": client_ts}
    entry, answer = plan_write(s, op, args, hlc)
    if entry is not None:
        entry["v"] = s.last_version + 1
        s.apply(entry)
    return entry, answer


class HybridLogicalClock(unittest.TestCase):
    def test_never_goes_back(self):
        wall = [1000]
        hlc = HLC(lambda: wall[0])
        a = hlc.now()
        wall[0] = 900                        # NTP stepped the clock back
        b = hlc.now()
        wall[0] = 1000
        c = hlc.now()
        self.assertLess(a, b)
        self.assertLess(b, c)
        self.assertEqual(b[0], 1000)

    def test_observe(self):
        hlc = HLC(lambda: 10)
        hlc.observe((50, 3))
        self.assertGreater(hlc.now(), (50, 3))


class LastWriteWins(unittest.TestCase):
    def setUp(self):
        self.wall = [1_000_000]
        self.hlc = HLC(lambda: self.wall[0])
        self.s = Storage()

    def test_newer_client_timestamp_wins_older_loses(self):
        put(self.s, self.hlc, "k", "late-but-newer", client_ts=999_500)
        entry, answer = put(self.s, self.hlc, "k", "early-but-older", client_ts=999_000)
        self.assertIsNone(entry)
        self.assertEqual(answer["conflict"], "lost")
        self.assertEqual(self.s.lookup("t", "k", None)[0]["attributes"]["v"], "late-but-newer")

    def test_equal_timestamp_keeps_the_stored_copy(self):
        put(self.s, self.hlc, "k", "first", client_ts=999_000)
        entry, _ = put(self.s, self.hlc, "k", "second", client_ts=999_000)
        self.assertIsNone(entry)

    def test_tombstone_beats_an_older_write(self):
        put(self.s, self.hlc, "k", "v1", client_ts=999_000)
        e, _ = plan_write(self.s, "delete", {"table": "t", "pk": "k", "sk": None, "client_ts": 999_800}, self.hlc)
        e["v"] = self.s.last_version + 1
        self.s.apply(e)
        entry, answer = put(self.s, self.hlc, "k", "resurrect?", client_ts=999_500)
        self.assertIsNone(entry)
        self.assertIsNone(answer["item"])
        self.assertIsNone(self.s.lookup("t", "k", None)[0])

    def test_write_without_timestamp_comes_after_stored_one(self):
        put(self.s, self.hlc, "k", "client-ahead", client_ts=self.wall[0] + 30_000)   # 30 s ahead
        entry, _ = put(self.s, self.hlc, "k", "server-stamped")
        self.assertIsNotNone(entry)
        self.assertGreater(tuple(entry["ts"]), (self.wall[0] + 30_000, 0))

    def test_far_future_timestamp_refused(self):
        with self.assertRaises(ValidationError) as cm:
            put(self.s, self.hlc, "k", "x", client_ts=self.wall[0] + MAX_FUTURE_MS + 1)
        self.assertEqual(cm.exception.code, "TIMESTAMP_IN_FUTURE")

    def test_timestamps_of_one_key_follow_the_log(self):
        for i, cts in enumerate([None, 999_000, None, 1_000_200, None]):
            self.wall[0] += 1
            put(self.s, self.hlc, "k", f"v{i}", client_ts=cts)
        cells = []
        _, v, ts = self.s.lookup_ts("t", "k", None)
        cells.append((v, ts))
        self.assertEqual(self.s.max_ts, ts)


class LwwOverHttp(ClusterBase):
    def test_out_of_order_writers(self):
        self.http("POST", "/tables", USERS)
        now = int(time.time() * 1000)
        st, _, h = self.http("PUT", "/tables/users/items/k1", {"attributes": {"v": "newer"}},
                             {"X-Kv-Timestamp": str(now)})
        self.assertEqual(st, 201)
        self.assertTrue(h["X-Kv-Timestamp"].startswith(str(now)))
        st, body, h = self.http("PUT", "/tables/users/items/k1", {"attributes": {"v": "older"}},
                                {"X-Kv-Timestamp": str(now - 5000)})
        self.assertEqual((st, h.get("X-Kv-Conflict"), body["winner"]["attributes"]["v"]), (200, "lost", "newer"))
        st, body, _ = self.http("GET", "/tables/users/items/k1")
        self.assertEqual(body["attributes"]["v"], "newer")
        st, body, h = self.http("DELETE", "/tables/users/items/k1", None, {"X-Kv-Timestamp": str(now - 1)})
        self.assertEqual((st, h.get("X-Kv-Conflict")), (200, "lost"))
        st, _, _ = self.http("DELETE", "/tables/users/items/k1")
        self.assertEqual(st, 204)
        st, _, _ = self.http("PUT", "/tables/users/items/k1", {"attributes": {"v": "x"}}, {"X-Kv-Timestamp": "abc"})
        self.assertEqual(st, 400)

    def test_leader_restart_keeps_clock_ahead(self):
        self.http("POST", "/tables", USERS)
        k = self.key_on("shard-a")
        future = int(time.time() * 1000) + 20_000
        self.http("PUT", f"/tables/users/items/{k}", {"attributes": {"v": 1}}, {"X-Kv-Timestamp": str(future)})
        rs = self.sets["shard-a"]
        rs.stop(rs.leader_id)
        rs.start(rs.leader_id)
        self.assertTrue(wait_until(lambda: len(self.coord.app.registry.shard("shard-a").replicas) == 3, 5))
        self.assertGreaterEqual(rs.nodes[rs.leader_id].app.hlc.value(), (future, 0))


# ---------------------------------------------------------------- agent access
class AgentAccess(unittest.TestCase):
    def setUp(self):
        self.coord = start_coordinator("single")
        self.coord.app.agent.key_sha256 = key_hash(KEY)
        self.coord.app.agent.tables = ["agent_notes"]
        self.http = Http(self.coord.url)
        self.http("POST", "/tables", NOTES)
        self.http("POST", "/tables", USERS)
        self.agent = {"X-Agent-Key": KEY}

    def tearDown(self):
        self.http.close()
        self.coord.stop()

    def test_normal_requests_unaffected(self):
        self.assertEqual(self.http("PUT", "/tables/users/items/u1", {"attributes": {"a": 1}})[0], 201)

    def test_allowed_operations(self):
        p = "/tables/agent_notes/items/n1"
        self.assertEqual(self.http("GET", "/tables/agent_notes", None, self.agent)[0], 200)
        self.assertEqual(self.http("HEAD", p, None, self.agent)[0], 404)
        self.assertEqual(self.http("PUT", p, {"attributes": {"t": "x"}}, self.agent)[0], 201)
        self.assertEqual(self.http("GET", p, None, self.agent)[0], 200)
        st, body, _ = self.http("PUT", p, {"attributes": {"t": "overwrite"}}, self.agent)
        self.assertEqual((st, body["error"]["code"]), (409, "ITEM_EXISTS"))   # create-only
        self.assertEqual(self.http("DELETE", p, None, self.agent)[0], 204)

    def test_refusals(self):
        cases = [
            ("GET", "/tables/agent_notes/items/n1", None, {"X-Agent-Key": "wrong"}, 401, "AGENT_KEY_INVALID"),
            ("GET", "/tables/users/items/u1", None, self.agent, 403, "TABLE_NOT_ALLOWED"),
            ("PATCH", "/tables/agent_notes/items/n1", {"attributes": {"a": 1}}, self.agent, 403, "AGENT_FORBIDDEN"),
            ("GET", "/tables/agent_notes/partitions/n1", None, self.agent, 403, "AGENT_FORBIDDEN"),
            ("DELETE", "/tables/agent_notes", None, self.agent, 403, "AGENT_FORBIDDEN"),
            ("POST", "/tables", {"name": "evil", "partition_key": {"name": "id", "type": "S"}}, self.agent, 403,
             "AGENT_FORBIDDEN"),
            ("GET", "/tables", None, self.agent, 403, "AGENT_FORBIDDEN"),
            ("GET", "/cluster/shards", None, self.agent, 403, "AGENT_FORBIDDEN"),
            ("PUT", "/tables/agent_notes/items/n2", {"attributes": {"a": 1}}, dict(self.agent, **{"X-Kv-Timestamp": "1"}),
             403, "AGENT_FORBIDDEN"),
            ("PUT", "/tables/agent_notes/items/n3", {"attributes": {"a": "x" * 20000}}, self.agent, 403,
             "AGENT_FORBIDDEN"),
        ]
        for method, path, body, headers, status, code in cases:
            st, resp, _ = self.http(method, path, body, headers)
            self.assertEqual((st, resp["error"]["code"] if resp else None), (status, code), (method, path))
        self.assertEqual(self.http("GET", "/tables/users", None)[0], 200)   # the table is untouched

    def test_disabled_without_key(self):
        self.coord.app.agent.key_sha256 = None
        st, body, _ = self.http("GET", "/tables/agent_notes/items/n1", None, self.agent)
        self.assertEqual((st, body["error"]["code"]), (401, "AGENT_ACCESS_DISABLED"))

    def test_policy_file(self):
        d = tempfile.mkdtemp()
        try:
            path = os.path.join(d, "agent.json")
            with open(path, "w") as f:
                json.dump({"key_sha256": key_hash("k"), "tables": ["a_t", "b_t"]}, f)
            p = AgentPolicy.load(path)
            self.assertTrue(p.enabled)
            self.assertEqual(p.tables, ["a_t", "b_t"])
            self.assertEqual(AgentPolicy.load(path, tables="x_t").tables, ["x_t"])
            self.assertFalse(AgentPolicy.load(os.path.join(d, "missing.json")).enabled)
        finally:
            shutil.rmtree(d)


# ---------------------------------------------------------------- cluster metrics and the monitor
def names(data, metric):
    return {tuple(sorted((d["Name"], d["Value"]) for d in x["Dimensions"])): x["Value"] for x in data
            if x["MetricName"] == metric}


class ClusterMetrics(ClusterBase):
    def test_monitor_data_and_lag_in_seconds(self):
        self.http("POST", "/tables", USERS)
        prev = {}
        st, cm, _ = self.http("GET", "/cluster/metrics")
        self.assertEqual(st, 200)
        build(cm, prev)
        for i in range(20):
            self.http("PUT", f"/tables/users/items/k{i}", {"attributes": {"i": i}})
            self.http("GET", f"/tables/users/items/k{i}")
        st, cm, _ = self.http("GET", "/cluster/metrics")
        self.assertEqual(sorted(cm["replicas"]), [f"shard-{s}-{i}" for s in "ab" for i in (1, 2, 3)])
        data, summary = build(cm, prev)
        self.assertEqual(summary["groups"]["write"]["requests"], 20)
        self.assertEqual(summary["groups"]["read"]["requests"], 20)
        up = names(data, "NodeUp")
        self.assertEqual(len(up), 7)
        self.assertTrue(all(v == 1 for v in up.values()))
        self.assertIn((("Node", "coordinator"), ("Op", "read")), names(data, "LatencyP99"))
        self.assertEqual(sum(names(data, "ShardRequests").values()), 40)
        self.assertEqual(sum(names(data, "ShardItems").values()), 20)

        # a follower stops; writes go on (W=2); the leader reports its lag in seconds
        rs = self.sets["shard-a"]
        rs.stop("shard-a-2")
        k = self.key_on("shard-a", start=100)
        self.http("PUT", f"/tables/users/items/{k}", {"attributes": {"x": 1}})
        time.sleep(0.3)
        st, cm, _ = self.http("GET", "/cluster/metrics")
        data, summary = build(cm, prev)
        self.assertEqual(names(data, "NodeUp")[(("Node", "shard-a-2"),)], 0)
        lag = names(data, "ReplicationLagSeconds")
        self.assertGreater(lag[(("Replica", "shard-a-2"),)], 0.2)
        self.assertEqual(lag[(("Replica", "shard-a-3"),)], 0)
        self.assertEqual(summary["shards"]["shard-a"]["replicas_up"], 2)

    def test_coordinator_down_is_one_value(self):
        data, summary = build(None, {})
        self.assertEqual(data, [{"MetricName": "NodeUp", "Value": 0.0, "Unit": "None",
                                 "Dimensions": [{"Name": "Node", "Value": "coordinator"}]}])


# ---------------------------------------------------------------- gateway
class AgentGateway(unittest.TestCase):
    def setUp(self):
        self.coord = start_coordinator("single")
        self.coord.app.agent.key_sha256 = key_hash(KEY)
        Http(self.coord.url)("POST", "/tables", NOTES)
        gw = Gateway(self.coord.url, rate=1000)
        self.gw = Running(gw.router, gw)
        self.http = Http(self.gw.url)

    def tearDown(self):
        self.http.close()
        self.gw.stop()
        self.coord.stop()

    def test_forwards_agent_requests_only(self):
        st, body, _ = self.http("GET", "/tables/agent_notes/items/n1")
        self.assertEqual((st, body["error"]["code"]), (401, "AGENT_KEY_MISSING"))
        st, _, h = self.http("PUT", "/tables/agent_notes/items/n1", {"attributes": {"a": 1}}, {"X-Agent-Key": KEY})
        self.assertEqual(st, 201)
        self.assertIn("X-Kv-Version", h)
        self.assertEqual(self.http("GET", "/tables/agent_notes/items/n1", None, {"X-Agent-Key": KEY})[0], 200)
        self.assertEqual(self.http("GET", "/cluster/shards", None, {"X-Agent-Key": KEY})[0], 404)
        self.assertEqual(self.http("PATCH", "/tables/agent_notes/items/n1", {"attributes": {}},
                                   {"X-Agent-Key": KEY})[0], 405)
        self.assertEqual(self.http("GET", "/gateway/health")[0], 200)

    def test_token_bucket(self):
        t = [0.0]
        b = TokenBucket(rate=1, burst=2, clock=lambda: t[0])
        self.assertEqual([b.take(), b.take(), b.take()], [True, True, False])
        t[0] = 1.0
        self.assertTrue(b.take())


# ---------------------------------------------------------------- MCP server
class McpProtocol(unittest.TestCase):
    def setUp(self):
        self.cfg = kvstore_mcp.Config({"KV_MCP_URL": "http://127.0.0.1:1", "KV_MCP_AGENT_KEY": "k",
                                       "KV_MCP_TABLES": "agent_notes"})

    def rpc(self, method, params=None, msg_id=1):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if msg_id is not None:
            msg["id"] = msg_id
        return kvstore_mcp.handle(self.cfg, msg)

    def test_initialize_negotiates_version(self):
        r = self.rpc("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
        self.assertEqual(r["result"]["protocolVersion"], "2024-11-05")
        r = self.rpc("initialize", {"protocolVersion": "1999-01-01", "capabilities": {}})
        self.assertEqual(r["result"]["protocolVersion"], kvstore_mcp.PROTOCOL_VERSIONS[0])
        self.assertIn("tools", r["result"]["capabilities"])

    def test_tools_and_annotations(self):
        tools = {t["name"]: t for t in self.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(sorted(tools), ["create_record", "delete_record", "exists_record", "read_record"])
        self.assertTrue(tools["read_record"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["delete_record"]["annotations"]["destructiveHint"])
        self.assertEqual(tools["read_record"]["inputSchema"]["properties"]["table"]["enum"], ["agent_notes"])

    def test_notification_gets_no_reply_and_unknown_method_an_error(self):
        self.assertIsNone(self.rpc("notifications/initialized", msg_id=None))
        self.assertEqual(self.rpc("resources/list")["error"]["code"], -32601)
        self.assertEqual(self.rpc("tools/call", {"name": "update_record", "arguments": {}})["error"]["code"], -32602)

    def test_tool_errors_are_results(self):
        r = self.rpc("tools/call", {"name": "read_record", "arguments": {"table": "users", "pk": "1"}})
        self.assertTrue(r["result"]["isError"])
        self.assertEqual(r["result"]["structuredContent"]["error"], "TABLE_NOT_ALLOWED")
        r = self.rpc("tools/call", {"name": "read_record", "arguments": {"table": "agent_notes", "pk": "1"}})
        self.assertEqual(r["result"]["structuredContent"]["error"], "STORE_UNREACHABLE")

    def test_stdio_loop(self):
        lines = [json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}), "not json",
                 json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})]
        out = io.StringIO()
        kvstore_mcp.serve(self.cfg, io.StringIO("\n".join(lines) + "\n"), out)
        replies = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual(replies[0], {"jsonrpc": "2.0", "id": 1, "result": {}})
        self.assertEqual(replies[1]["error"]["code"], -32700)
        self.assertEqual(len(replies), 2)


class McpAgainstGateway(unittest.TestCase):
    """The MCP server's tools, through the gateway, against a coordinator."""

    def setUp(self):
        self.coord = start_coordinator("single")
        self.coord.app.agent.key_sha256 = key_hash(KEY)
        Http(self.coord.url)("POST", "/tables", NOTES)
        gw = Gateway(self.coord.url, rate=1000)
        self.gw = Running(gw.router, gw)
        self.cfg = kvstore_mcp.Config({"KV_MCP_URL": self.gw.url, "KV_MCP_AGENT_KEY": KEY})

    def tearDown(self):
        self.gw.stop()
        self.coord.stop()

    def call(self, name, **args):
        r = kvstore_mcp.handle(self.cfg, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                          "params": {"name": name, "arguments": args}})
        return r["result"]["isError"], r["result"]["structuredContent"]

    def test_lifecycle(self):
        self.assertEqual(self.call("exists_record", table="agent_notes", pk="n1")[1]["exists"], False)
        err, res = self.call("create_record", table="agent_notes", pk="n1", attributes={"text": "hi"})
        self.assertFalse(err)
        self.assertEqual(self.call("read_record", table="agent_notes", pk="n1")[1]["attributes"], {"text": "hi"})
        err, res = self.call("create_record", table="agent_notes", pk="n1", attributes={"text": "again"})
        self.assertEqual((err, res["error"]), (True, "ITEM_EXISTS"))
        self.assertEqual(self.call("delete_record", table="agent_notes", pk="n1")[1]["deleted"], True)
        self.assertEqual(self.call("delete_record", table="agent_notes", pk="n1")[1]["deleted"], False)
        self.assertEqual(self.call("read_record", table="agent_notes", pk="n1")[1]["found"], False)
        err, res = self.call("read_record", table="users", pk="1")
        self.assertEqual((err, res["error"]), (True, "TABLE_NOT_ALLOWED"))


if __name__ == "__main__":
    unittest.main()
