# M3 benchmark: replicated store against the M2 baseline

Spec: `benchmarking` in `openspec/changes/setup-m3-replication`. Procedure: `docs/m3/aws_guide_uk.md`,
section 9. Raw output of every run: `bench/raw/<run>/` (as in M2, plus `status-before.txt`,
`status-after.txt`, `quorum-before.json`, `quorum-after.json`, `divergence-after.txt`).

Nothing below is measured yet. Fill it in from the runs; do not copy numbers from anywhere else.

## Setup

| | |
|---|---|
| Date, region | TODO, us-east-1 |
| Release | `m3-v1` (`command_outputs/deploy-m3-v1.txt`) |
| Coordinator, replicas | `t3.micro`, `CpuCredits: standard`; placement in ADR 0012 |
| Bench host | `t3.small`, public subnet A |
| Quorum | N = 3, W = 2, R = 2 |
| YCSB | binding sha256 from `params.txt` (same binding as M2) |
| Workload | A (50 % read, 50 % update, zipfian), 10 fields × 100 bytes, `readallfields=true` |
| Records / operations / threads | 100 000 / 200 000 / 8 (as the M2 baseline) |
| Runs | TODO: three run directories |

## Comparison

Output of `python3 capstone-m3/bench/compare.py <M2 baseline dir> <M3 run 1> <M3 run 2> <M3 run 3>`:

TODO: paste the table.

The M2 baseline (`capstone-m2/bench/results.md`): load 1 404.5 ops/s, INSERT p99 14.05 ms; run 1 520.4 ops/s,
READ p99 12.10 ms, UPDATE p99 12.48 ms.

## Replicas during the run

- Reads per replica during the run phase (`quorum-after.json` minus `quorum-before.json`, `asked`): TODO
- Lag at the end of the run and divergence check (`status-after.txt`, `divergence-after.txt`): TODO
- Log size per replica after the run (`log_MB` in `status-after.txt`): TODO
- CPU utilization of the coordinator and of the two leaders during the run (EC2 → Monitoring): TODO, screenshots `images/M3-bench-cpu-*.png`

## Why p99 changed

TODO, from the numbers above. What to separate (design.md, Risks; ADR 0009, Consequences):

- writes: leader fsync + one leader-follower round trip + follower fsync, and waiting for the per-shard write lock;
- reads: the slower of two parallel answers, the thread-pool handoff in the coordinator, two requests per read on the coordinator's CPU;
- which node was busiest (CPU graphs): the coordinator, or the leaders.
