# M2 benchmark: baseline

Spec: `benchmarking` in `openspec/changes/setup-m2-sharding`. Procedure: README, "Benchmark".
This file is filled in from the AWS run: `run_ycsb.sh` prints the relevant lines (also in `summary.txt`), and the raw
directory is copied to `bench/raw/<run>/`. YCSB reports latencies in microseconds; the tables below use milliseconds.
Every value marked TODO comes from that run. Nothing here is measured yet.

## Setup

| | |
|---|---|
| Date, region | TODO (`params.txt`) |
| Release | TODO (git SHA, from `params.txt`) |
| Coordinator, shards | `t3.micro` (2 vCPU, 1 GiB, burstable), private subnets A / A / B |
| Bench host | TODO instance type, public subnet A, calls the coordinator's private IP |
| YCSB | 0.17.0 core, binding `capstone.ycsb.KvStoreClient`, binding sha256 TODO |
| Table | `usertable`, partition key `id` (S), no sort key |
| Workload | A (50 % read, 50 % update, zipfian), 10 fields × 100 bytes |
| Records / operations / threads | TODO / TODO / TODO |

Why workload A: TODO in your own words. Points to consider: it sends reads and writes through
the ring in equal shares; E needs scans, which the store does not offer (ADR 0006); B and C
are read-mostly and say little about the write path; D keeps inserting, so memory grows on
1 GiB shards during the run.

## Results

Fill these from `summary.txt`, `ring.json` and `shards-after-load.json` of the run.

### Load phase

Throughput: TODO ops/s over TODO s.

| Operation | Count | Avg ms | p95 ms | p99 ms | Max ms | Not OK |
|---|---|---|---|---|---|---|
| INSERT | | | | | | |

### Run phase

Throughput: TODO ops/s over TODO s.

| Operation | Count | Avg ms | p95 ms | p99 ms | Max ms | Not OK |
|---|---|---|---|---|---|---|
| READ | | | | | | |
| UPDATE | | | | | | |

### Distribution after load

ADR 0005 predicts the split from the ring shares.

| Shard | Ring share | Records |
|---|---|---|
| shard-a | | |
| shard-b | | |

## Observations

TODO. Questions worth answering with the numbers:

- Which resource saturated first? Watch `top` on the bench host during the run, and CPU
  credit balance of the coordinator in the EC2 console (Monitoring tab).
- How far apart are p95 and p99, and do the max latencies line up with the `-s` status
  lines in `run.log` (credit exhaustion, GC on the bench host)?
- Did any operation return something other than `OK` (column "Not OK")?

## Use in later milestones

M3 (replication) and M5 (autoscaling) repeat this run with the same workload, record count,
operation count, thread count and instance types, so the difference comes from the change.
