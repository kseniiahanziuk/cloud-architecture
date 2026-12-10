## Why

Milestone 2 left a sharded store whose records live in the memory of one process per shard. The M2 run on AWS showed what that means: with shard-b stopped, every key it owns answered `503`, and after it started again its records were gone (README, "What the AWS run showed", row "Shard failure"). Milestone 3 adds durability: every shard becomes a replica set of three nodes, every write is stored on disk on more than one of them before it is acknowledged, and reads are spread over all replicas.

Constraints carried over from M1 and M2 that shape this change:

- Learner Lab allows at most 9 instances at a time, stopped ones included (`capstone-m1/quotas_and_budget.md`). M2 used 4.
- Private subnets reach only S3 (gateway endpoint), no NAT (ADR 0007). Nothing can be installed on a private node from the internet, so no Kafka, RabbitMQ or Python packages.
- Nodes run the Amazon Linux 2023 system Python 3.9 with the standard library (ADR 0007).
- Budget: $50 for M2 to M5. M2 measured 1 520 ops/s and p99 of about 12 ms on `t3.micro` nodes (`capstone-m2/bench/results.md`); the M3 benchmark repeats that run.
- Learner Lab stops all instances at the end of a session and starts them again at the next Start Lab. EBS volumes and private IPs survive stop/start; instance memory does not.

## What Changes

- Each of the two shards becomes a replica set of N = 3: one leader and two followers, fixed by configuration (instance tags). Six replica instances instead of two shards.
- The leader takes every write of its shard, appends the result to an append-only replication log on its own disk (one checksummed JSON line per entry, fsync) and applies it. The entry's position in the log is its version.
- Followers pull the leader's log with long polling, append what they receive to their own log (fsync), apply it, and acknowledge it by asking for the next position. The leader answers a write after W − 1 = 1 follower has confirmed it (W = 2), or `503 WRITE_NOT_CONFIRMED` after 1 s.
- A restarted replica rebuilds its records from its own log and asks the leader only for the entries after its last one. A follower that starts with an empty log registers with the coordinator only after it has caught up.
- The coordinator sends writes to the shard's leader and answers reads with a quorum: it asks R = 2 replicas in parallel, starting at a round-robin position so reads are spread over all three, replaces a replica that fails or is slow, and returns the answer with the highest version. R + W > N, so a read always reaches a replica that has the latest confirmed write. Deletes are tombstones with their own version.
- Replicas register with the coordinator with shard ID, replica ID, role and URL, and send their replication status with every heartbeat. `GET /cluster/shards` shows every replica's role, last version, lag and reads.
- Optional task: Merkle trees over 256 key buckets on every replica, and `GET /cluster/shards/{id}/divergence` on the coordinator, which finds keys that differ between replicas without reading the log.
- The application stack runs a coordinator, six replicas and the bench host: 8 of the 9 allowed instances. Replicas of each shard are spread over both private subnets (two AZs), and the two leaders are in different AZs.
- Delivery: the same `deploy.sh` and pipeline, now from `capstone-m3/`; the M2 pipeline no longer deploys. The M2 application stack is deleted before the first M3 deploy.
- The M2 benchmark (YCSB workload A, 100 000 records, 200 000 operations, 8 threads) is repeated against the replicated store and compared with the M2 baseline.

## Out of scope

- Leader failover and elections. While a leader is down, its shard refuses writes; reads still work from the followers. Failure detection and recovery are M4.
- Conflict resolution and concurrent writers. There is one writer per shard, so there are no conflicts to resolve; versioning with vector clocks or timestamps and last-write-wins are M4.
- Leaderless replication, hinted handoff, read repair.
- Log compaction and snapshots. The log grows with every write; the 8 GiB volumes hold far more than the benchmark writes.
- Rebuilding a leader that lost its disk from a follower (described as a manual procedure in `design.md`, not automated).
- Changing the number of shards or replicas at run time (M5).
- Authentication and TLS between nodes; the security groups limit who can connect.

## Decisions required before implementation (ADRs)

Mandatory for M3:

- ADR 0009: values of N, W, R (and how a quorum read chooses replicas)
- ADR 0010: replica synchronisation mechanism (who copies, push or pull, acknowledgement, catch-up)
- ADR 0011: log structure and ordering guarantees (where the log lives, format, durability point, versions, deletes)

Also needed before code, because they decide what the templates and the deploy look like:

- ADR 0012: replica placement and infrastructure within the Learner Lab limits

No implementation task starts until these four ADRs are written.

## Capabilities

### New Capabilities

- `shard-replication`: replica sets, replication log, follower synchronisation, acknowledgements, quorum reads, anti-entropy check.

### Modified Capabilities

- `kv-api`: records carry a version (`X-Kv-Version`); new error codes for unconfirmed writes and missing quorums.
- `shard-routing`: replicas register with ID and role; writes go to the leader, reads to a quorum.
- `app-infrastructure`: six replicas with their data on EBS, a security group rule for replication.
- `delivery-pipeline`: the pipeline and `deploy.sh` move to `capstone-m3/`, the rollout waits for six registered replicas.
- `benchmarking`: the M2 run repeated, with the replicas' state before and after.
- `network` (M1): unchanged.

## Impact

- New: `capstone-m3/` (copied from `capstone-m2/` and changed), `app/kvstore/replica.py`, `replog.py`, `quorum.py`, `merkle.py`; `scripts/kvctl.py`; `bench/compare.py`; `.github/workflows/m3-pipeline.yml`; ADRs 0009 to 0012 in `capstone-m3/docs/adr/`.
- Changed: `capstone-m2/` is not changed, except that `m2-pipeline.yml` no longer deploys.
- AWS: the M2 `capstone-app` stack is replaced by the M3 one: 7 `t3.micro` and 1 `t3.small` instead of 3 and 1, eight 8 GiB gp3 volumes. At $0.0104 an hour per `t3.micro` and about $0.021 per `t3.small` (us-east-1 on-demand), the stack costs about $0.094 per lab hour, plus the volumes while the stack exists.
