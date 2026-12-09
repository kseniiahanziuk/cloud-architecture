# ADR 0006: Partition key strategy

## Context

A table is registered with a partition key and, optionally, a sort key (the optional compound key from the M2 task). The coordinator has to decide which bytes it hashes onto the ring (ADR 0005). That choice decides:

- which records end up together on one shard;
- which operations can be answered by one shard and which would need all of them;
- where hot spots appear.

YCSB, which produces the baseline, uses one string key per record (`user` followed by a hashed number) and no sort key.

## Options considered

**Hash the partition key only; the sort key is not hashed.** All items with the same partition key live on one shard, so "all items of partition X ordered by sort key" is answered by one shard. This is DynamoDB's model. A partition that grows large, or receives most of the traffic, cannot be spread: it stays on one shard.

**Hash partition key and sort key together.** Spreads even a single huge partition over all shards, but a partition query becomes a scatter-gather over every shard with a merge, and the sort key loses its purpose.

**Range partitioning on the key.** Keeps keys in order across shards, so range scans work (YCSB workload E). Needs split and merge logic to stay balanced, and monotonically increasing keys (timestamps, sequence numbers) send every new write to the last range. That is the problem the milestone's consistent hashing is meant to avoid.

**Include the table name in the hashed bytes, or not.** Without it, partition key `1` in every table lands on the same shard, so popular small keys from many tables pile up together. With it, the same key in different tables is spread independently; nothing in this store needs records of different tables to be co-located (no joins, no transactions).

## Decision

- Routing key = `table name` + byte `0x00` + canonical form of the partition key value. The sort key is not hashed.
- Key types: `S` (string, non-empty, at most 2,048 bytes in UTF-8, as in DynamoDB) and `N` (number). Numbers use a canonical text form (`decimal.Decimal(...).normalize()` written without exponent), so `10`, `10.0` and `1E+1` are the same key. Booleans are rejected as numbers.
- A table without a sort key stores one item per partition key. A table with a sort key stores many items per partition, ordered by the sort key (numerically for `N`, by code points for `S`).
- `GET /tables/{t}/partitions/{pk}` returns one partition from one shard. There is no scan across partitions.
- For YCSB: table `usertable`, partition key `id` of type `S`, no sort key.

## Consequences

- Any single-item operation touches exactly one shard, and so does a partition query.
- A hot partition key is a hot shard. Clients should use high-cardinality partition keys (user ID, device ID) and put low-cardinality values (date, status) in the sort key, not the other way round. The store cannot fix a bad choice; M5 rebalancing moves ranges of the ring, not single keys.
- YCSB keys are already high-cardinality and hashed, so the benchmark measures the router rather than a skewed key choice. Its zipfian request distribution still makes a few keys hot; those land on whichever shard owns them.
- Workload E (scan) is not supported, which the benchmark procedure states.
- The table name is part of the routing key, so renaming a table would move all its records. The API has no rename.

## Where it lives

- `capstone-m2/app/kvstore/tables.py` (validation, canonical form, `routing_key`)
- `capstone-m2/app/kvstore/coordinator.py` (routes by `routing_key`)
- `capstone-m2/app/kvstore/storage.py` (partition → sort key → item)
- `capstone-m2/app/tests/test_units.py` (key rules), `test_http.py` (compound key, partition query, one partition on one shard)
