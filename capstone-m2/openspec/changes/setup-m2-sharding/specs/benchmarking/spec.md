## ADDED Requirements

### Requirement: YCSB binding
The project SHALL provide a YCSB 0.17.0 binding that maps `insert` to `PUT`, `read` to `GET` (with field projection), `update` to `PATCH` and `delete` to `DELETE`, and reports `NOT_IMPLEMENTED` for `scan`.

#### Scenario: Round trip
- **WHEN** the binding inserts a record and reads it back against a running store
- **THEN** both return `OK` and the read returns the inserted field values

### Requirement: Baseline run
The project SHALL benchmark the sharded store on AWS with YCSB from the bench host and keep the raw output and parameters.

#### Scenario: Recorded baseline
- **WHEN** the benchmark script finishes
- **THEN** a results directory contains the load and run outputs, the parameters (workload, record and operation counts, threads), the deployed version and the ring ownership shares, and `bench/results.md` summarises throughput and p95/p99 latency per operation
