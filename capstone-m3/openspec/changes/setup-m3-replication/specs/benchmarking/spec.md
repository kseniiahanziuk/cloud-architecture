## MODIFIED Requirements

### Requirement: M3 run compared with the M2 baseline
The project SHALL repeat the M2 benchmark (workload A, 100 000 records, 200 000 operations, 8 threads, the same instance types) against the replicated store, keep the raw output, and compare throughput and average / p95 / p99 latency per operation with the M2 baseline.

#### Scenario: Recorded comparison
- **WHEN** `run_ycsb.sh` finishes on the bench host
- **THEN** its results directory also contains the replicas' status before and after, the per-replica read counts and a divergence check, and `bench/results.md` contains the table printed by `bench/compare.py` with an explanation of every difference larger than the run-to-run noise
