# ADR 0005: Hash function and number of virtual nodes

## Context

The coordinator maps each record to a shard by hashing its routing key (ADR 0006) onto a consistent hashing ring. M2 runs 2 shards; M5 adds and removes shards at run time, so the ring must keep data movement small when membership changes. Two parameters decide how good the ring is:

- the hash function, which must give the same result in every process and on every machine (so Python's built-in `hash()`, randomised per process by `PYTHONHASHSEED`, is out), be uniform on keys that look alike (`user1`, `user2`, ...), and be available on the nodes without installing anything (ADR 0007);
- the number of virtual nodes per shard, which trades balance against ring size.

The numbers below come from `capstone-m2/tools/ring_sim.py` (standard library only, about a second to run). Balance is measured from arc lengths over 40 differently named shard sets, because one ring layout is a single random sample; a separate check with 200,000 real YCSB keys confirms that key shares follow arc shares.

| Hash, vnodes | 2 shards: busiest shard above even share, mean / worst | 3 shards: mean / worst | Ring share moved to a new 3rd shard (ideal 33.3 %) |
|---|---|---|---|
| BLAKE2b-64, 1 | 57.1 % / 98.4 % | 91.5 % / 188.2 % | 32.9 % |
| BLAKE2b-64, 32 | 8.8 % / 24.4 % | 16.2 % / 36.7 % | 32.4 % |
| BLAKE2b-64, 64 | 5.4 % / 17.2 % | 11.9 % / 27.1 % | 33.1 % |
| BLAKE2b-64, 128 | 5.0 % / 13.0 % | 7.2 % / 14.1 % | 33.1 % |
| BLAKE2b-64, 256 | 4.1 % / 12.6 % | 6.2 % / 15.9 % | 33.3 % |
| BLAKE2b-64, 512 | 2.4 % / 8.7 % | 3.9 % / 12.1 % | 33.6 % |
| CRC32, 128 | 6.9 % / 15.3 % | 12.1 % / 24.3 % | 32.3 % |

Hash speed in CPython on the machine that ran the experiment: BLAKE2b, MD5 and SHA-1 (first 8 bytes) all about 2.6 to 2.8 million keys per second; CRC32 about 11.6 million. At M2 request rates (thousands per second) all of them are negligible next to JSON parsing.

## Options considered

**Hash function**

- *BLAKE2b with an 8-byte digest.* In `hashlib` since Python 3.6, produces exactly 64 bits without truncation, no known weakness that matters here, as fast as MD5 in CPython.
- *MD5 or SHA-1, first 8 bytes.* Same quality for this purpose and widely used in rings (Cassandra's older partitioner used MD5). On FIPS-restricted builds `hashlib.md5` can be refused unless called with `usedforsecurity=False`; not a problem on AL2023 by default, but a trap to avoid.
- *MurmurHash3 or xxHash.* Standard in Cassandra, Dynamo-style stores and Java rings, and faster. Not in the Python standard library: `mmh3` or `xxhash` would have to be shipped to the private nodes as compiled wheels (ADR 0007).
- *CRC32.* Fastest, but a checksum: 32 bits only, and in the experiment its rings were consistently less balanced than the cryptographic hashes at the same vnode count (row above; at 3 shards the mean is about twice as bad).

**Virtual nodes**

- *1 per shard (plain consistent hashing).* Balance depends on luck: with 2 shards one of them gets on average 57 % more than its share.
- *32 to 64.* Imbalance falls to 5–12 % on average but the worst cases stay at 17–37 %.
- *128.* Mean 5 % (2 shards) and 7 % (3 shards), worst case about 13–14 %.
- *256 to 512.* Better again, mainly in the worst case. The ring is still tiny (1,024 positions for 2 shards × 512), so the cost is not lookup time but the number of separate ranges each shard owns, which in M5 is the number of ranges a migration job has to walk.

## Decision

- Hash: BLAKE2b with `digest_size=8`, read as a big-endian unsigned 64-bit integer. The same function places virtual nodes (label `"<shard_id>#<i>"`) and keys.
- 128 virtual nodes per shard, configurable (`--vnodes`, stack parameter `VnodeCount`).
- A key belongs to the first virtual node clockwise from its hash (`bisect_right` over sorted positions, wrapping to the first). Equal positions are ordered by shard ID, so every coordinator builds the same ring.
- The ring is rebuilt as a new immutable object when membership changes and swapped in; requests already routed keep using the ring they started with.
- Shard identity on the ring is the shard ID (`shard-a`), not its address, so a shard that comes back with a new IP keeps its keys.

## Consequences

- With 2 shards, expect one shard to hold about 5 % more than half the keys on average, up to about 13 % in an unlucky layout. The actual split for the deployed names is visible at `GET /cluster/ring` and is reported with the benchmark.
- Adding a third shard moves about a third of the keys, the theoretical minimum; with modulo hashing (`hash % n`) going from 2 to 3 shards would move about two thirds.
- 128 is a compromise picked for M2. If M5 shows the migration job is slowed by many small ranges, or balance matters more than expected, the parameter changes without code changes; the ring would be rebuilt and keys would move, so that change itself needs migration.
- Moving off BLAKE2b later changes every key's position, which is equivalent to resharding everything.

## Where it lives

- `capstone-m2/app/kvstore/ring.py` (`hash64`, `HashRing`, and `ShardRegistry`, which rebuilds the ring on registration)
- `capstone-m2/tools/ring_sim.py`
- `capstone-m2/app/tests/test_units.py`, class `Ring` (determinism, balance bound, minimal movement)

## To verify

- `GET /cluster/ring` on AWS after both shards register: record the two ownership shares in the benchmark results. Verified 2026-12-09: shares 0.4927 / 0.5073 (`command_outputs/demo.txt`); after loading 100 000 records the shards held 49 091 / 50 909 (`bench/results.md`).
