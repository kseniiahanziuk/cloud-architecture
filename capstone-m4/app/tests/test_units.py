"""Unit tests: keys and tables (ADR 0006), the ring and shard registry (ADR 0005),
the versioned store and its operations, the replication log (ADR 0011),
quorum settings and merging (ADR 0009), replica registration and read order,
Merkle comparison. No network."""
import hashlib
import os
import shutil
import tempfile
import threading
import unittest

from kvstore import merkle
from kvstore.httpserver import Conflict, NotFound, ValidationError
from kvstore.quorum import merge_get, merge_query, newest
from kvstore.replica import QuorumSettings
from kvstore.replog import LogCorrupted, ReplicationLog, encode
from kvstore.ring import HashRing, ShardRegistry, hash64, replica_index
from kvstore.storage import WRITE_OPS, Storage, Store
from kvstore.tables import TableDef, canonical, item_key, routing_key, sort_value, typed


class CanonicalNumbers(unittest.TestCase):
    def c(self, raw):
        return canonical(raw, "N", "pk", 2048)

    def test_equivalent_forms(self):
        self.assertEqual(self.c("10"), "10")
        self.assertEqual(self.c("10.0"), "10")
        self.assertEqual(self.c("1E+1"), "10")
        self.assertEqual(self.c("0010.500"), "10.5")

    def test_zero_and_negative_zero(self):
        self.assertEqual(self.c("-0"), "0")
        self.assertEqual(self.c("0.000"), "0")

    def test_rejects_non_numbers(self):
        for raw in ("abc", "NaN", "Infinity", "", "1e"):
            with self.assertRaises(ValidationError, msg=raw):
                self.c(raw)

    def test_precision_is_not_rounded_away(self):
        self.assertEqual(self.c("1" * 38), "1" * 38)
        with self.assertRaises(ValidationError):
            self.c("1" * 39)  # would be rounded: two keys could merge

    def test_range(self):
        with self.assertRaises(ValidationError):
            self.c("1E+200")
        with self.assertRaises(ValidationError):
            self.c("1E-200")

    def test_typed_and_sort_value(self):
        self.assertEqual(typed("10", "N"), 10)
        self.assertEqual(typed("2.5", "N"), 2.5)
        self.assertLess(sort_value("2", "N"), sort_value("10", "N"))
        self.assertGreater(sort_value("2", "S"), sort_value("10", "S"))


class Strings(unittest.TestCase):
    def test_empty_and_long(self):
        with self.assertRaises(ValidationError):
            canonical("", "S", "pk", 2048)
        with self.assertRaises(ValidationError):
            canonical("é" * 1025, "S", "pk", 2048)  # 2050 bytes in UTF-8
        self.assertEqual(canonical("a/b c", "S", "pk", 2048), "a/b c")


class Tables(unittest.TestCase):
    def test_valid_and_round_trip(self):
        d = {"name": "orders", "partition_key": {"name": "c", "type": "S"}, "sort_key": {"name": "n", "type": "N"}}
        self.assertEqual(TableDef.from_dict(d).to_dict(), d)

    def test_invalid(self):
        bad = [
            {"name": "ab", "partition_key": {"name": "id", "type": "S"}},
            {"name": "bad name", "partition_key": {"name": "id", "type": "S"}},
            {"name": "users", "partition_key": {"name": "id", "type": "B"}},
            {"name": "users"},
            {"name": "users", "partition_key": {"name": "id", "type": "S"}, "sort_key": {"name": "id", "type": "S"}},
            {"name": "users", "partition_key": {"name": "id", "type": "S"}, "extra": 1},
            [],
        ]
        for d in bad:
            with self.assertRaises(ValidationError, msg=str(d)):
                TableDef.from_dict(d)


class ItemKeys(unittest.TestCase):
    simple = TableDef.from_dict({"name": "users", "partition_key": {"name": "id", "type": "S"}})
    compound = TableDef.from_dict({"name": "orders", "partition_key": {"name": "c", "type": "S"},
                                   "sort_key": {"name": "n", "type": "N"}})

    def test_shapes(self):
        k = item_key(self.simple, "u1", None)
        self.assertEqual((k.pk, k.sk, k.key_attrs), ("u1", None, {"id": "u1"}))
        k = item_key(self.compound, "c1", "07")
        self.assertEqual((k.pk, k.sk, k.key_attrs), ("c1", "7", {"c": "c1", "n": 7}))

    def test_wrong_shape(self):
        with self.assertRaises(ValidationError):
            item_key(self.simple, "u1", "x")
        with self.assertRaises(ValidationError):
            item_key(self.compound, "c1", None)
        with self.assertRaises(ValidationError):
            item_key(self.compound, "c1", "seven")


class RoutingKey(unittest.TestCase):
    def test_table_name_included_sort_key_not(self):
        self.assertEqual(routing_key("users", "u1"), b"users\x00u1")
        self.assertNotEqual(routing_key("a_table", "1"), routing_key("b_table", "1"))


KEYS = [f"usertable\x00user{i}".encode() for i in range(20000)]


class Ring(unittest.TestCase):
    def test_hash_is_stable(self):
        # Fixed value: if this changes, every key in a deployed store moves (ADR 0005).
        self.assertEqual(hash64(b"usertable\x00user1"), hash64(b"usertable\x00user1"))
        self.assertEqual(hash64(b"abc"), int.from_bytes(hashlib.blake2b(b"abc", digest_size=8).digest(), "big"))

    def test_deterministic_regardless_of_order(self):
        a = HashRing(["shard-a", "shard-b"], 128)
        b = HashRing(["shard-b", "shard-a", "shard-a"], 128)
        self.assertEqual([a.owner(k) for k in KEYS[:2000]], [b.owner(k) for k in KEYS[:2000]])

    def test_empty_ring(self):
        ring = HashRing([], 128)
        self.assertFalse(ring)
        with self.assertRaises(LookupError):
            ring.owner(b"x")
        self.assertEqual(ring.ownership(), {})

    def test_single_shard_owns_everything(self):
        ring = HashRing(["only"], 4)
        self.assertEqual({ring.owner(k) for k in KEYS[:500]}, {"only"})
        self.assertAlmostEqual(ring.ownership()["only"], 1.0)

    def test_ownership_sums_to_one_and_matches_keys(self):
        ring = HashRing(["shard-a", "shard-b"], 128)
        own = ring.ownership()
        self.assertAlmostEqual(sum(own.values()), 1.0, places=9)
        share = sum(1 for k in KEYS if ring.owner(k) == "shard-a") / len(KEYS)
        self.assertAlmostEqual(share, own["shard-a"], delta=0.02)

    def test_balance_with_128_vnodes(self):
        # ADR 0005: worst case observed about 13 % above an even share for 2 shards.
        own = HashRing(["shard-a", "shard-b"], 128).ownership()
        self.assertLess(max(own.values()), 0.5 * 1.15)

    def test_join_moves_keys_only_to_the_new_shard(self):
        two = HashRing(["shard-a", "shard-b"], 128)
        three = HashRing(["shard-a", "shard-b", "shard-c"], 128)
        moved = 0
        for k in KEYS:
            before, after = two.owner(k), three.owner(k)
            if before != after:
                moved += 1
                self.assertEqual(after, "shard-c")
        self.assertAlmostEqual(moved / len(KEYS), three.ownership()["shard-c"], delta=0.02)
        self.assertLess(moved / len(KEYS), 0.45)

    def test_leave_moves_only_the_leaving_shards_keys(self):
        three = HashRing(["shard-a", "shard-b", "shard-c"], 128)
        two = HashRing(["shard-a", "shard-b"], 128)
        for k in KEYS:
            if three.owner(k) != "shard-c":
                self.assertEqual(three.owner(k), two.owner(k))

    def test_wraps_around(self):
        ring = HashRing(["shard-a", "shard-b"], 8)
        first = ring.owner_of_hash(0)
        self.assertEqual(ring.owner_of_hash((1 << 64) - 1), first)

    def test_describe(self):
        d = HashRing(["shard-a", "shard-b"], 16, version=3).describe()
        self.assertEqual((d["ring_version"], d["vnodes"], d["positions"], d["hash"]), (3, 16, 32, "blake2b-64"))


def args(**kw):
    base = {"table": "t1", "pk": "p", "sk": None, "key": {"id": "p"}, "attributes": {"a": 1}}
    base.update(kw)
    return base


def apply(store, op, a):
    """The M2 answers, built from the M3 versioned store as the coordinator builds them."""
    if op in WRITE_OPS:
        return store.write(op, a)[0]
    r = store.read(op, a)
    if op == "get":
        item, _ = merge_get([r], a.get("fields"))
        if item is None:
            raise NotFound("item not found", "ITEM_NOT_FOUND")
        return {"item": item}
    if op == "exists":
        return {"exists": r["found"]}
    if op == "query":
        return {"items": merge_query([r], a.get("sk_type"), a.get("limit", 100))}
    return r


class Operations(unittest.TestCase):
    def setUp(self):
        self.s = Store()

    def test_put_create_then_replace(self):
        self.assertTrue(apply(self.s, "put", args())["created"])
        r = apply(self.s, "put", args(attributes={"b": 2}))
        self.assertFalse(r["created"])
        self.assertEqual(apply(self.s, "get", args())["item"]["attributes"], {"b": 2})

    def test_if_not_exists(self):
        apply(self.s, "put", args())
        with self.assertRaises(Conflict):
            apply(self.s, "put", args(attributes={"b": 2}, if_not_exists=True))
        self.assertEqual(apply(self.s, "get", args())["item"]["attributes"], {"a": 1})

    def test_update_merges_and_does_not_touch_old_object(self):
        apply(self.s, "put", args(attributes={"a": 1, "b": 1}))
        before = apply(self.s, "get", args())["item"]
        after = apply(self.s, "update", args(attributes={"b": 2, "c": 3}))["item"]
        self.assertEqual(after["attributes"], {"a": 1, "b": 2, "c": 3})
        self.assertEqual(before["attributes"], {"a": 1, "b": 1})

    def test_update_missing(self):
        with self.assertRaises(NotFound):
            apply(self.s, "update", args())

    def test_exists_delete(self):
        self.assertFalse(apply(self.s, "exists", args())["exists"])
        apply(self.s, "put", args())
        self.assertTrue(apply(self.s, "exists", args())["exists"])
        apply(self.s, "delete", args())
        self.assertFalse(apply(self.s, "exists", args())["exists"])
        with self.assertRaises(NotFound):
            apply(self.s, "delete", args())

    def test_projection(self):
        apply(self.s, "put", args(attributes={"a": 1, "b": 2, "c": 3}))
        item = apply(self.s, "get", args(fields=["a", "c", "zz"]))["item"]
        self.assertEqual(item["attributes"], {"a": 1, "c": 3})

    def test_query_orders_numbers_numerically(self):
        for sk in ("10", "2", "33"):
            apply(self.s, "put", args(sk=sk, sk_type="N", key={"id": "p", "n": int(sk)}))
        items = apply(self.s, "query", args(sk_type="N", limit=10))["items"]
        self.assertEqual([i["key"]["n"] for i in items], [2, 10, 33])
        self.assertEqual(len(apply(self.s, "query", args(sk_type="N", limit=2))["items"]), 2)

    def test_drop_and_stats(self):
        apply(self.s, "put", args())
        apply(self.s, "put", args(table="t2"))
        self.assertEqual(apply(self.s, "stats", {}), {"tables": {"t1": 1, "t2": 1}, "items": 2, "last_version": 2})
        self.assertTrue(apply(self.s, "drop_table", {"table": "t1"})["dropped"])
        self.assertEqual(apply(self.s, "stats", {})["items"], 1)

    def test_bad_internal_requests(self):
        for op, a in [("put", {"table": "t1"}), ("get", {"pk": "p"}), ("put", args(sk="x", sk_type="N")),
                      ("put", args(sk="x", sk_type="Q")), ("update", args(attributes=[]))]:
            with self.assertRaises(ValidationError, msg=(op, a)):
                apply(self.s, op, a)
        with self.assertRaises(NotFound):
            self.s.write("nope", {})
        with self.assertRaises(NotFound):
            self.s.read("nope", {})

    def test_concurrent_updates_do_not_lose_writes(self):
        apply(self.s, "put", args(attributes={}))

        def worker(n):
            for i in range(200):
                apply(self.s, "update", args(attributes={f"w{n}_{i}": i}))

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(apply(self.s, "get", args())["item"]["attributes"]), 8 * 200)
        self.assertEqual(self.s.storage.last_version, 1 + 8 * 200)


class Versions(unittest.TestCase):
    """ADR 0011: one counter per shard, every write gets the next number;
    deletes are tombstones; a drop is a floor for the whole table."""

    def test_every_write_gets_the_next_version(self):
        s = Store()
        self.assertEqual(s.write("put", args())[1], 1)
        self.assertEqual(s.write("update", args(attributes={"b": 2}))[1], 2)
        self.assertEqual(s.write("put", args(pk="q", key={"id": "q"}))[1], 3)
        self.assertEqual(s.read("get", args())["version"], 2)

    def test_failed_write_uses_no_version(self):
        s = Store()
        with self.assertRaises(NotFound):
            s.write("delete", args())
        self.assertEqual(s.storage.last_version, 0)

    def test_tombstone_beats_older_value(self):
        old, new = Store(), Store()
        for st in (old, new):
            st.write("put", args())
        new.write("delete", args())
        a, b = old.read("get", args()), new.read("get", args())
        self.assertEqual((a["found"], a["version"]), (True, 1))
        self.assertEqual((b["found"], b["version"]), (False, 2))
        item, version = merge_get([a, b], None)
        self.assertIsNone(item)
        self.assertEqual(version, 2)

    def test_drop_floor_beats_lagging_copy(self):
        lagging, current = Store(), Store()
        for st in (lagging, current):
            st.write("put", args())
        current.write("drop_table", {"table": "t1"})
        a, b = lagging.read("get", args()), current.read("get", args())
        self.assertEqual(b, {"found": False, "version": 2, "ts": None, "item": None})
        self.assertIsNone(merge_get([a, b], None)[0])
        q = merge_query([lagging.read("query", args()), current.read("query", args())], None, 10)
        self.assertEqual(q, [])

    def test_entries_replay_to_the_same_state(self):
        logged = []
        s = Store(persist=logged.append)
        s.write("put", args())
        s.write("put", args(pk="q", key={"id": "q"}, sk=None))
        s.write("delete", args())
        s.write("update", args(pk="q", attributes={"z": 1}))
        replay = Storage()
        for e in logged:
            replay.apply(e)
        self.assertEqual(replay.leaf_hashes(), s.storage.leaf_hashes())
        with self.assertRaises(ValueError):
            replay.apply(logged[0])          # out of order

    def test_merge_query_picks_newest_per_sort_key(self):
        a = {"floor": 0, "entries": [{"sk": "1", "version": 5, "item": {"v": "old"}},
                                     {"sk": "2", "version": 6, "item": {"v": "two"}}]}
        b = {"floor": 0, "entries": [{"sk": "1", "version": 9, "item": {"v": "new"}},
                                     {"sk": "2", "version": 7, "item": None}]}
        self.assertEqual(merge_query([a, b], "N", 10), [{"v": "new"}])
        self.assertEqual(newest([{"version": 3}, {"version": 8}, {"version": 1}]), {"version": 8})


class ReplicationLogFile(unittest.TestCase):
    """ADR 0011: one checksummed JSON line per entry, fsync before a write counts."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def entries(self, n, start=1):
        return [{"v": v, "op": "set", "t": "t1", "pk": f"k{v}", "sk": None, "skt": "S",
                 "item": {"key": {"id": f"k{v}"}, "attributes": {"n": v}}} for v in range(start, start + n)]

    def reopen(self):
        log = ReplicationLog(self.dir)
        st = Storage()
        log.open(st.apply)
        return log, st

    def test_append_reopen_and_read_after(self):
        log, _ = self.reopen()
        log.ensure_id()
        log.append(self.entries(5))
        log.append(self.entries(3, start=6))
        log.close()
        log2, st = self.reopen()
        self.assertEqual((log2.last_version, st.last_version), (8, 8))
        self.assertEqual(log2.log_id, log.log_id)
        self.assertEqual([e["v"] for e in log2.read_after(5, 100)], [6, 7, 8])
        self.assertEqual([e["v"] for e in log2.read_after(0, 2)], [1, 2])
        self.assertEqual(log2.read_after(8, 100), [])

    def test_gap_is_refused(self):
        log, _ = self.reopen()
        log.append(self.entries(2))
        with self.assertRaises(ValueError):
            log.append(self.entries(1, start=4))

    def test_torn_last_line_is_cut_off(self):
        log, _ = self.reopen()
        log.append(self.entries(3))
        log.close()
        with open(log.path, "ab") as f:
            f.write(encode(self.entries(1, start=4)[0])[:-20])   # a crash in the middle of a write
        log2, st = self.reopen()
        self.assertTrue(log2.dropped_tail)
        self.assertEqual(st.last_version, 3)
        log2.append(self.entries(1, start=4))                     # the file continues cleanly
        log2.close()
        self.assertEqual(self.reopen()[1].last_version, 4)

    def test_damage_in_the_middle_stops_the_replica(self):
        log, _ = self.reopen()
        log.append(self.entries(3))
        log.close()
        with open(log.path, "rb") as f:
            lines = f.readlines()
        lines[1] = lines[1].replace(b'"n":2', b'"n":7')            # checksum no longer matches
        with open(log.path, "wb") as f:
            f.writelines(lines)
        with self.assertRaises(LogCorrupted):
            self.reopen()

    def test_older_entries_come_from_the_file(self):
        import kvstore.replog as replog
        old = replog.RECENT
        replog.RECENT = 3
        try:
            log, _ = self.reopen()
            log.append(self.entries(10))
            self.assertEqual([e["v"] for e in log.read_after(2, 4)], [3, 4, 5, 6])   # from disk
            self.assertEqual([e["v"] for e in log.read_after(8, 4)], [9, 10])        # from memory
        finally:
            replog.RECENT = old

    def test_empty_log_has_no_id_and_follower_adopts(self):
        log, _ = self.reopen()
        self.assertIsNone(log.log_id)
        log.adopt_id("abc")
        log.close()
        log2, _ = self.reopen()          # still empty: the ID is dropped, it belongs to no history
        self.assertIsNone(log2.log_id)
        self.assertFalse(os.path.exists(log2.id_path))


class Quorum(unittest.TestCase):
    def test_settings(self):
        self.assertEqual(QuorumSettings(3, 2, 2).to_dict(), {"n": 3, "w": 2, "r": 2, "r_plus_w_gt_n": True})
        QuorumSettings(3, 1, 3)
        QuorumSettings(3, 3, 1)
        for n, w, r in [(3, 1, 2), (3, 2, 1), (3, 0, 3), (3, 4, 2), (3, 2, 4)]:
            with self.assertRaises(ValueError, msg=(n, w, r)):
                QuorumSettings(n, w, r)
        self.assertTrue(QuorumSettings(3, 1, 1, allow_weak=True).weak)

    def test_overlap_holds_for_every_choice_of_replicas(self):
        """R + W > N: every set of R replicas meets every set of W replicas."""
        from itertools import combinations
        for n, w, r in [(3, 2, 2), (3, 1, 3), (3, 3, 1), (5, 3, 3)]:
            for ws in combinations(range(n), w):
                for rs in combinations(range(n), r):
                    self.assertTrue(set(ws) & set(rs), (n, w, r, ws, rs))
        self.assertTrue(any(not set(ws) & set(rs) for ws in combinations(range(3), 1)
                            for rs in combinations(range(3), 2)))   # W=1, R=2 can miss


class Replicas(unittest.TestCase):
    def setUp(self):
        self.now = [1000.0]
        self.reg = ShardRegistry(vnodes=8, heartbeat_seconds=5, replication_factor=3, skip_after_failure=5,
                                 clock=lambda: self.now[0])

    def reg3(self, shard="shard-a"):
        for i, role in ((1, "leader"), (2, "follower"), (3, "follower")):
            self.reg.register(shard, f"http://10.0.0.{i}:8081", None, f"{shard}-{i}", role)

    def test_replica_ids(self):
        self.assertEqual(replica_index("shard-a", "shard-a-2"), 2)
        self.assertIsNone(replica_index("shard-a", "shard-b-2"))
        self.assertIsNone(replica_index("shard-a", "shard-a"))
        for rid, role in [("shard-a-4", "follower"), ("shard-b-1", "leader"), ("shard-a-2", "boss")]:
            with self.assertRaises(ValidationError, msg=rid):
                self.reg.register("shard-a", "http://10.0.0.9:8081", None, rid, role)

    def test_one_ring_entry_per_shard_and_second_leader_refused(self):
        self.reg3()
        self.assertEqual(self.reg.ring().shard_ids, ("shard-a",))
        self.assertEqual(self.reg.ring().version, 1)
        with self.assertRaises(Conflict):
            self.reg.register("shard-a", "http://10.0.0.2:8081", None, "shard-a-2", "leader")
        self.assertEqual(self.reg.shard("shard-a").leader.replica_id, "shard-a-1")

    def test_read_order_rotates_and_puts_failed_last(self):
        self.reg3()
        shard = self.reg.shard("shard-a")
        firsts = [self.reg.read_order(shard)[0].replica_id for _ in range(6)]
        self.assertEqual(sorted(set(firsts)), ["shard-a-1", "shard-a-2", "shard-a-3"])
        self.reg.mark_failed(shard, "shard-a-2")
        for _ in range(3):
            self.assertEqual(self.reg.read_order(shard)[-1].replica_id, "shard-a-2")
        self.now[0] += 6                       # skip time over: back in the rotation
        self.assertIn("shard-a-2", [self.reg.read_order(shard)[0].replica_id for _ in range(3)])

    def test_stale_replica_goes_last(self):
        self.reg3()
        self.now[0] += 16
        for rid in ("shard-a-1", "shard-a-3"):
            self.reg.register("shard-a", "http://10.0.0.1:8081", None, rid, "leader" if rid.endswith("1") else "follower")
        shard = self.reg.shard("shard-a")
        self.assertEqual(self.reg.read_order(shard)[-1].replica_id, "shard-a-2")
        states = {r["replica_id"]: r["state"] for r in self.reg.describe()[0]["replicas"]}
        self.assertEqual(states["shard-a-2"], "stale")

    def test_m2_style_registration_is_the_leader(self):
        self.reg.register("shard-x", "http://10.0.0.1:8081")
        self.assertEqual(self.reg.shard("shard-x").leader.replica_id, "shard-x-1")


class MerkleCompare(unittest.TestCase):
    def tree_api(self, storage):
        return (lambda level, nodes: merkle.node_hashes(storage, level, nodes)["hashes"],
                lambda b: storage.bucket_keys(b))

    def test_equal_and_different(self):
        a, b = Store(), Store()
        for i in range(500):
            for st in (a, b):
                st.write("put", args(pk=f"k{i}", key={"id": f"k{i}"}))
        fa, ba = self.tree_api(a.storage)
        fb, bb = self.tree_api(b.storage)
        same = merkle.diverging_keys(fa, fb, ba, bb)
        self.assertTrue(same["equal"])
        self.assertEqual(same["requests"], 2)
        a.write("update", args(pk="k42", attributes={"x": 1}))       # only on a
        diff = merkle.diverging_keys(fa, fb, ba, bb)
        self.assertFalse(diff["equal"])
        self.assertEqual([k["pk"] for k in diff["keys"]], ["k42"])
        self.assertEqual(len(diff["differing_buckets"]), 1)
        self.assertLessEqual(diff["requests"], 2 * (merkle.DEPTH + 1) + 2)

    def test_dropped_table_shows_in_the_root(self):
        a, b = Store(), Store()
        for st in (a, b):
            st.write("drop_table", {"table": "gone"})
        a.storage._floors["gone"] = 99            # same keys, different drop
        fa, ba = self.tree_api(a.storage)
        fb, bb = self.tree_api(b.storage)
        r = merkle.diverging_keys(fa, fb, ba, bb)
        self.assertFalse(r["equal"])
        self.assertTrue(r["floors_differ"])


class StaleState(unittest.TestCase):
    def test_marked_stale_but_kept_on_ring(self):
        now = [1000.0]
        reg = ShardRegistry(vnodes=8, heartbeat_seconds=5, clock=lambda: now[0])
        reg.register("shard-a", "http://10.0.0.1:8081")
        now[0] += 16  # more than 3 missed beats
        self.assertEqual(reg.describe()[0]["replicas"][0]["state"], "stale")
        self.assertEqual(reg.describe()[0]["state"], "degraded")
        self.assertEqual(reg.owner(b"x").shard_id, "shard-a")
        reg.register("shard-a", "http://10.0.0.2:8081")  # comes back with a new IP
        self.assertEqual((reg.describe()[0]["state"], reg.owner(b"x").url), ("up", "http://10.0.0.2:8081"))


if __name__ == "__main__":
    unittest.main()
