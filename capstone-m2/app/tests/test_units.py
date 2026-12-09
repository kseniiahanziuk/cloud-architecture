"""Unit tests: keys and tables (ADR 0006), the ring and shard registry (ADR 0005),
the store and its operations. No network."""
import hashlib
import threading
import unittest

from kvstore.httpserver import Conflict, NotFound, ValidationError
from kvstore.ring import HashRing, ShardRegistry, hash64
from kvstore.storage import Storage, apply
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


class Operations(unittest.TestCase):
    def setUp(self):
        self.s = Storage()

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
        items = apply(self.s, "query", args(limit=10))["items"]
        self.assertEqual([i["key"]["n"] for i in items], [2, 10, 33])
        self.assertEqual(len(apply(self.s, "query", args(limit=2))["items"]), 2)

    def test_drop_and_stats(self):
        apply(self.s, "put", args())
        apply(self.s, "put", args(table="t2"))
        self.assertEqual(apply(self.s, "stats", {}), {"tables": {"t1": 1, "t2": 1}, "items": 2})
        self.assertTrue(apply(self.s, "drop_table", {"table": "t1"})["dropped"])
        self.assertEqual(apply(self.s, "stats", {})["items"], 1)

    def test_bad_internal_requests(self):
        for op, a in [("put", {"table": "t1"}), ("get", {"pk": "p"}), ("query", args(limit=0)),
                      ("put", args(sk="x", sk_type="N")), ("get", args(fields="a"))]:
            with self.assertRaises(ValidationError, msg=(op, a)):
                apply(self.s, op, a)
        with self.assertRaises(NotFound):
            apply(self.s, "nope", {})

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


class StaleState(unittest.TestCase):
    def test_marked_stale_but_kept_on_ring(self):
        now = [1000.0]
        reg = ShardRegistry(vnodes=8, heartbeat_seconds=5, clock=lambda: now[0])
        reg.register("shard-a", "http://10.0.0.1:8081")
        now[0] += 16  # more than 3 missed beats
        self.assertEqual(reg.describe()[0]["state"], "stale")
        self.assertEqual(reg.owner(b"x").shard_id, "shard-a")
        reg.register("shard-a", "http://10.0.0.2:8081")  # comes back with a new IP
        self.assertEqual((reg.describe()[0]["state"], reg.owner(b"x").url), ("up", "http://10.0.0.2:8081"))


if __name__ == "__main__":
    unittest.main()
