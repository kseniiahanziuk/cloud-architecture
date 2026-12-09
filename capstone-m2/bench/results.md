# M2 benchmark: baseline

Spec: `benchmarking` in `openspec/changes/setup-m2-sharding`. Procedure: root README, "Milestone 2", "Benchmark".
Raw output of every run is in `bench/raw/<run>/` (`params.txt`, YCSB `load.txt` / `run.txt` with `-s` status lines in
`load.log` / `run.log`, `summary.txt`, ring and shard state before and after). YCSB reports latencies in microseconds;
the tables below use milliseconds.

## Setup

| | |
|---|---|
| Date, region | 2026-12-09, us-east-1 |
| Release | `m2-v1` (release archive sha256 `dcddbbb467fb967d…`), deployed by `scripts/deploy.sh`, see `command_outputs/deploy-m2-v1.txt` |
| Coordinator, shards | `t3.micro` (2 vCPU, 1 GiB, burstable, `CpuCredits: standard`), private subnets A / A / B |
| Bench host | `t3.small` (2 vCPU, 2 GiB), public subnet A, calls the coordinator's private IP |
| YCSB | 0.17.0 core on OpenJDK 21.0.13, binding `capstone.ycsb.KvStoreClient`, binding sha256 `ae800bdd2b9fce2d…` |
| Table | `usertable`, partition key `id` (S), no sort key, created fresh by `run_ycsb.sh` for every run |
| Workload | A (50 % read, 50 % update, zipfian), 10 fields × 100 bytes, `readallfields=true` |
| Records / operations / threads | 100 000 / 200 000 / 8 |
| Baseline run | `bench/raw/20261209T222758Z-workloada-r100000-o200000-t8/` |

Why workload A: the store is a key-value store, so the operations that matter are point reads and point writes by
key, and workload A sends both through the ring in equal shares, with a zipfian key distribution that gives a few hot
keys as real traffic does. The other core workloads fit worse: E needs range scans, which the store does not offer
(ADR 0006); B and C are read-mostly and say little about the write path; D keeps inserting new records, so memory on
the 1 GiB shards grows during the run and the result depends on run length.

## Choosing the thread count

Short trial runs before the baseline: 20 000 records, 50 000 operations, workload A, a fresh `usertable` per run.
The series was run twice (22:15 and 22:23 UTC). Each `summary.txt` has two `[OVERALL], Throughput` lines: the first
is the load phase (inserts only), the second the run phase (reads and updates). The table shows both.

| Threads | Load, ops/s (1st / 2nd) | Run, ops/s (1st / 2nd) | Run READ p99, ms (1st / 2nd) |
|---|---|---|---|
| 2 | 1 028 / 927 | 1 175 / 1 139 | 4.6 / 5.2 |
| 4 | 1 370 / 1 366 | 1 492 / 1 518 | 8.1 / 7.8 |
| 8 | 1 276 / 1 256 | 1 415 / 1 527 | 19.7 / 12.2 |
| 16 | 1 337 / 1 273 | 1 464 / 1 537 | 28.1 / 22.3 |

Run-phase throughput grows from 2 to 4 threads and then stays at about 1 400–1 540 ops/s, while p99 keeps rising with
the thread count. That is a saturated server: extra clients only wait in a longer queue. The knee is at 4 threads.
The baseline uses 8, a point past the knee, so it measures the store at saturation; M3 and M5 use the same 8 threads.
The p99 at 8 threads differs between the two series (19.7 against 12.2 ms), so single short runs are noisy in the tail.

## Results

### Load phase

Throughput: 1 404.5 ops/s over 71.2 s.

| Operation | Count | Avg ms | p95 ms | p99 ms | Max ms | Not OK |
|---|---|---|---|---|---|---|
| INSERT | 100 000 | 5.66 | 8.94 | 14.05 | 189.1 | 0 |

### Run phase

Throughput: 1 520.4 ops/s over 131.5 s.

| Operation | Count | Avg ms | p95 ms | p99 ms | Max ms | Not OK |
|---|---|---|---|---|---|---|
| READ | 99 901 | 5.07 | 8.26 | 12.10 | 254.5 | 0 |
| UPDATE | 100 099 | 5.40 | 8.56 | 12.48 | 169.6 | 0 |

### Distribution after load

ADR 0005 predicts the split from the ring shares.

| Shard | Ring share | Records | Share of records |
|---|---|---|---|
| shard-a | 0.4927 | 49 091 | 0.4909 |
| shard-b | 0.5073 | 50 909 | 0.5091 |

The measured split is within 0.2 percentage points of the ring shares.

## Observations

- Every one of the 400 000 operations returned `OK`; the YCSB logs show no connection errors, so keep-alive connections
  from 8 client threads held for the whole run (ADR 0004).
- The numbers are self-consistent: 8 threads / 1 520 ops/s = 5.3 ms per operation, which matches the measured averages
  (5.07 and 5.40 ms). Each client thread is almost always waiting on the store.
- The bench host was not the limit. `top` during a repeat of the 8-thread, 100 000 / 200 000 run (22:56 UTC,
  `images/S29b-bench-top-main.png`; that repeat's YCSB output is not in `bench/raw/`) shows Java at 26–37 % of one vCPU
  in steady state and the host 79 % idle. Java was at about 149 % only in the first seconds, which fits JVM start-up and
  JIT compilation and may also explain the 254 ms READ in the first 10 s. During the second 2-thread trial
  (22:24:35, `images/S29-bench-top.png`) Java used 69 % of one vCPU. So with 8 client threads waiting on the store,
  the client has spare CPU, and the ceiling of about 1 500 ops/s is on the server side.
- CPU credits did not run out on the instances whose balance was captured (`images/S27-credits-before.png`,
  `images/S30-credits-during.png`). The crops do not show the instance name, and the two graphs disagree at 21:45
  (about 6 against 12 credits), so they come from two different instances. On `S30`, which covers the benchmark, the
  balance stayed above 20 credits, so that instance was not throttled to baseline. For the other nodes this is not shown.
- Which server component saturates first, the coordinator or the shards, is not established: their CPU utilization was
  not captured. ADR 0007 expects the coordinator to be the limit (CPython, a thread per connection, one extra network hop
  per request); the flat throughput from 4 threads on fits that, but a measurement is needed before saying so.
- The run phase has two slow 10-second intervals, at 50 s (1 036 ops/s, READ max 176 ms) and at 110 s (1 359 ops/s,
  READ max 132 ms), against about 1 600 ops/s elsewhere (`run.log`). The first interval also has a 254 ms READ, which
  is warm-up. The cause of the two dips is not established. Candidates: the status reporter, which every 30 s runs the
  AWS CLI on every node (`deploy/report-status.sh`), Python garbage collection on a node, or the network.
- The load phase is slower than the run phase (1 404 against 1 520 ops/s). Every insert writes all 10 fields (about
  1 KB of body), while an update in workload A writes one field.

## Use in later milestones

M3 (replication) and M5 (autoscaling) repeat this run with the same workload, record count, operation count, thread
count and instance types, so the difference comes from the change. Capture coordinator and shard CPU utilization in
those runs, so the bottleneck question above gets an answer.
