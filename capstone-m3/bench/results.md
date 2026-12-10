# M3 benchmark: replicated store against the M2 baseline

Spec: `benchmarking` in `openspec/changes/setup-m3-replication`. Procedure: `docs/m3/aws_guide_uk.md`,
section 9. Raw output: `bench/raw/20261210T152011Z-workloada-r100000-o200000-t8/` (as in M2, plus
`status-before.txt`, `status-after.txt`, `quorum-before.json`, `quorum-after.json`, `divergence-after.txt`).

## Setup

| | |
|---|---|
| Date, region | 2026-12-10, us-east-1 |
| Release | `m3-v1` (`command_outputs/deploy-m3-v1.txt`) |
| Coordinator, replicas | `t3.micro`, `CpuCredits: standard`; placement in ADR 0012 (`command_outputs/instances.txt`) |
| Bench host | `t3.small`, public subnet A (us-east-1a) |
| Quorum | N = 3, W = 2, R = 2 |
| YCSB | binding sha256 `ae800bdd2b9fce2d`, the same binding as the M2 baseline; OpenJDK 21.0.13 |
| Workload | A (50 % read, 50 % update, zipfian), 10 fields × 100 bytes, `readallfields=true` |
| Records / operations / threads | 100 000 / 200 000 / 8, as the M2 baseline |
| Runs | one: `20261210T152011Z` (load 15:20–15:23, run 15:23–15:26 UTC). Two more were discarded, see below |

One run, as for the M2 baseline. A second clean run was not possible in the same session: the coordinator's CPU credit balance was at zero after the discarded runs (below), and a run on a throttled coordinator measures the throttling, not replication.

## Comparison

`python3 capstone-m3/bench/compare.py capstone-m2/bench/raw/20261209T222758Z-workloada-r100000-o200000-t8 bench/raw/20261210T152011Z-workloada-r100000-o200000-t8`
(`command_outputs/bench-compare.md`, `images/M3-bench-compare.png`):

| phase | operation | metric | M2 baseline | M3 | change |
|---|---|---|---|---|---|
| load | OVERALL | ops/s | 1 405 | 666 | -53 % |
| load | INSERT | avg ms | 5.66 | 11.92 | +111 % |
| load | INSERT | p95 ms | 8.94 | 18.02 | +101 % |
| load | INSERT | p99 ms | 14.05 | 26.18 | +86 % |
| run | OVERALL | ops/s | 1 520 | 920 | -40 % |
| run | READ | avg ms | 5.07 | 5.51 | +9 % |
| run | READ | p95 ms | 8.26 | 9.49 | +15 % |
| run | READ | p99 ms | 12.10 | 25.60 | +112 % |
| run | UPDATE | avg ms | 5.40 | 11.76 | +118 % |
| run | UPDATE | p95 ms | 8.56 | 17.01 | +99 % |
| run | UPDATE | p99 ms | 12.48 | 35.45 | +184 % |

Every operation returned `OK` in both runs (100 000 inserts; 99 845 reads, 100 155 updates).

## Was the run clean?

- **Alone on the cluster.** It finished at 15:26 UTC; the next run started at 15:32 (`params.txt` of each run).
- **Not throttled.** Throughput per 10-second interval (`load.log`, `run.log`) stays level to the end: load 595–700 ops/s, run 708–1 000 ops/s. A coordinator out of credits drops to tens of operations per second (the discarded run below). In the run phase, every 60 s one interval is lower (about 710–730 ops/s at 80, 140 and 200 s against about 930–1 000 in most other intervals). M2 showed similar dips; the cause is not established (candidates: the status reporter on every node, which runs the AWS CLI every 30 s; garbage collection).

## Replicas during the run

- **Reads per replica** (`status-after.txt`, coordinator's `asked` counter since its start): shard-a 33 523 / 33 518 / 33 524, shard-b 33 249 / 33 255 / 33 253. Each replica answered a third of its shard's read requests; with R = 2 that is two thirds of the shard's reads. 32 reads were hedged (a third replica asked after 50 ms), 0 failed.
- **Lag and divergence after the run**: lag 0 on every follower; shard-a at 99 653 and shard-b at 101 112 on all three replicas; every follower `same data` as its leader after 2 requests (`divergence-after.txt`).
- **Distribution**: 49 244 live records on shard-a, 51 058 on shard-b (49.1 / 50.9 %; the counts include the 302 records of the `demo` and `outage` tables from the checks). M2 split `usertable` 49 091 / 50 909: same ring, same split.
- **Log size**: 130.0 MB on shard-a for 99 653 entries, 131.9 MB on shard-b for 101 112, about 1.3 KB per entry (ADR 0011 estimated 1.1 KB; an update logs the whole item plus its key and JSON field names).
- **CPU** (EC2 basic monitoring, 5-minute averages, `images/M3-bench-cpu-*.png`): the 5-minute point covering the run is 38.5 % on the coordinator, 20.0 % on shard-a-1 and 19.6 % on shard-b-1. The coordinator does about twice the work of a leader. It is also the node whose CPU credit balance reached zero afterwards (screenshots of the balance were not kept).

## Why p99 changed

From the numbers above. The split between the causes below was not measured per request; this is the explanation the measurements support, not a breakdown. Measured with one run each for M2 and M3: the M2 trials at 8 threads gave READ p99 of 19.7 and 12.2 ms for identical settings, so tail changes of the size seen here are not established by one run; averages vary much less between runs. Timing the parts of the write path (lock wait, fsync, acknowledgement wait) in the leader is planned for the M4 metrics.

- **Writes (INSERT, UPDATE): average and p99 about doubled.** An acknowledged write in M3 adds, on top of the M2 path: the leader's fsync, the wait for the faster follower (a long-poll answer, the follower's fsync, its next fetch), and queueing behind the leader's per-shard write lock (ADR 0011). The average grew by about 6 ms (5.4 → 11.8 ms for updates), which is the size of this added path under load. UPDATE p99 grew more than INSERT p99 (+184 % against +86 %). Not measured, possible reasons: in the run phase updates compete on the coordinator with the reads' extra replica requests, and workload A's zipfian keys send many updates to the same few keys, so to the same leader and its write lock.
- **Reads: average almost unchanged (+9 %), p99 doubled.** A read now waits for the slower of two parallel replica answers, so its average barely moves while its tail follows the slower replica of each pair. A replica that is busy storing replicated entries at that moment answers later (not measured separately). The coordinator hands each replica call to a thread pool and parses two answers per read, on a CPU that is already the busiest in the cluster.
- **Throughput fell 40–53 %.** With 8 client threads always waiting (closed loop), throughput is threads divided by latency: 8 / 11.9 ms ≈ 670 ops/s in the load phase, close to the measured 666. This shows that the numbers are consistent, not why latency rose. The run phase mixes cheap reads and expensive updates and lands in between (920 ops/s).
- **Which node is busiest.** The coordinator: highest CPU, and the only node that ran out of CPU credits afterwards. This is not a saturation measurement: the CPU figure is a 5-minute average over a run phase of about 3.5 minutes, and running out of credits shows only that it used more than its 10 % baseline. M2 left the question open; M3 narrows it to the coordinator but does not settle it. In M3 the coordinator sends 1.5 replica requests per client operation on average in the run phase (one per update, two per read) instead of one, and parses every answer.

## Discarded runs

| Run | Why discarded |
|---|---|
| `20261210T153202Z` (kept in `bench/raw/discarded/`) | Overlapped with a second run started at 15:35:58: that run deleted and re-created `usertable` while this one was running. From 90 s into the run phase, throughput fell from about 950 to 40–80 ops/s and stayed there for 37 minutes. The coordinator's CPU credit balance reached zero (instances in `standard` mode are then held to their baseline, 10 % per vCPU on `t3.micro`). |
| `20261210T153558Z` | The overlapping run; stopped by hand, results not uploaded. |

Procedure changed afterwards: the guide now checks that no run is active before starting one, and asks to check the coordinator's and leaders' CPU credit balance first.
