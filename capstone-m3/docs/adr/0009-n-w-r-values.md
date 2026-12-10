# ADR 0009: Values of N, W and R

## Context

M3 turns each shard into a replica set. Three numbers decide how durable and how consistent the store is, and what a write and a read cost:

- N, the replication factor: how many replicas hold every key of a shard;
- W, how many replicas must have stored a write (fsync, ADR 0011) before the client gets its acknowledgement;
- R, how many replicas a read asks; the coordinator returns the newest of their answers.

The course asks for leader-based replication with W = 1 "for single-leader", and for R + W > N. These two do not fit together for every N: with N = 3, W = 1 needs R = 3, so every read would wait for the slowest replica and fail when any one replica is down. W in this ADR counts the leader: W = 2 means the leader and one follower. This deviates from the assignment's "W = 1 for single-leader" on purpose: with W = 1 the only setting that keeps R + W > N for N = 3 is R = 3, which loses reads whenever one replica is down (table below).

Limits from the environment: at most 9 instances (`capstone-m1/quotas_and_budget.md`); M2 used a coordinator, two shards and a bench host. Two shards with N replicas each plus the coordinator and the bench host is 2N + 2 instances.

## Options considered

**N**

- *N = 2.* 6 instances. One replica down leaves one copy, so the shard can no longer keep both W ≥ 2 (durability) and availability.
- *N = 3.* 8 instances, one left for experiments. The smallest N where a majority (2) survives one failure: one replica down, reads and writes still work with W = R = 2.
- *N = 4 or more.* 10 or more instances, over the lab limit with two shards.

**W and R, for N = 3**

| W | R | R + W > N | One follower down | Leader down | Read cost | Write cost |
|---|---|---|---|---|---|---|
| 1 | 3 | yes | reads fail | reads fail, writes fail | slowest of 3 | leader's fsync only |
| 1 | 2 | **no**: a read can miss the latest write | works | reads work | slower of 2 | leader's fsync only |
| 2 | 2 | yes | works | reads work, writes fail | slower of 2 | leader + fastest follower |
| 3 | 1 | yes | writes fail | writes fail | one replica | slowest follower |
| 2 | 1 | **no** | works | reads work | one replica | leader + fastest follower |

**How a read picks its R replicas**

- *Always the leader plus one follower.* The leader serves every read: no load spreading, which the task requires.
- *Random R of N.* Spreads load on average, but two reads in a row can hit the same replica pair, and the spread is harder to show.
- *Round-robin start per shard.* Each read starts one replica further, so with R = 2 of N = 3 each replica serves exactly two thirds of the reads, and a replica that just failed can be skipped.

## Decision

- **N = 3, W = 2, R = 2.** One replica of a shard may be down without any client-visible effect.
- W, R and N are settings on every node (`--write-quorum`, `--read-quorum`, `--replication-factor`; stack parameters `WriteQuorum`, `ReadQuorum`). Every node refuses to start unless 1 ≤ W ≤ N, 1 ≤ R ≤ N and R + W > N. `--allow-weak-quorum` exists only for local experiments (a test uses it to show the stale read); the stack has no such parameter.
- Reads ask R replicas in parallel, starting at a round-robin position per shard. A replica that failed in the last 5 s, or missed 3 heartbeats, is asked last. If a replica fails, the next one is asked; if fewer than R have answered after 50 ms, the next one is asked too (hedging). The first R answers are used; the highest version wins (ADR 0011). Fewer than R answers: `503 QUORUM_NOT_REACHED`.

## Consequences

- **Why reads see the latest acknowledged write.** An acknowledged write is on W = 2 of the 3 replicas; a read asks R = 2. Two sets of 2 out of 3 always share at least one replica (2 + 2 > 3), and that replica has a version at least as new as the write. `tests/test_units.py`, `Quorum.test_overlap_holds_for_every_choice_of_replicas`, checks every combination for N = 3 and also that W = 1, R = 2 has pairs that do not meet.
- **Availability.** One replica down: both quorums still reachable. Two down: that shard refuses reads and writes. Leader down: reads work from the followers; writes fail because there is no failover in M3 (ADR 0010).
- **CP, not AP.** Under a partition the shard refuses instead of answering from fewer replicas. Example: shard-a's leader is cut off from both followers. Writes to shard-a get `503 WRITE_NOT_CONFIRMED` after 1 s; reads still work from the two followers and return every acknowledged write. R + W ≤ N, which would trade consistency for availability, is refused at start.
- **Latency.** A write waits for the leader's fsync plus the faster follower's round trip and fsync; the slower follower does not hold it up, so W = 2 has a shorter tail than W = 3. A read waits for the slower of two parallel answers instead of one; a dead replica adds at most the 50 ms hedge delay once and is then skipped. The M3 benchmark measures both against M2.
- **Load.** With R = 2 the coordinator sends two requests per read instead of one, and every replica serves two thirds of its shard's reads. The replicas do more work in total than the single M2 shard did, which the benchmark will show if the replicas, not the coordinator, are the limit.
- **Cost.** 8 instances (7 × `t3.micro`, 1 × `t3.small`), about $0.094 per lab hour at on-demand prices (`t3.micro` $0.0104/h, `t3.small` about $0.021/h, us-east-1).

## Where it lives

- `capstone-m3/app/kvstore/replica.py`: `QuorumSettings` (the start-up check), `ReplicaNode.wait_for_followers` (W)
- `capstone-m3/app/kvstore/quorum.py`: `QuorumReader` (R, replacement, hedging), `merge_get`, `merge_query`
- `capstone-m3/app/kvstore/ring.py`: `ShardRegistry.read_order`, `mark_failed`
- `capstone-m3/iac/app.yaml`: parameters `WriteQuorum`, `ReadQuorum`, tags `Kv*Quorum`

## To verify

- On AWS, `GET /cluster/quorum` after the benchmark: `asked` close to equal for the three replicas of each shard.
- On AWS, one follower stopped: `kvctl.py check` returns only `200`, and the `failed` counter grows by at most a few requests before the replica is skipped.
