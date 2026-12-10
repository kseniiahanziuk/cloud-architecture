## 1. Decisions (before any code)

- [x] 1.1 ADR 0009: values of N, W, R and how a quorum read picks replicas
- [x] 1.2 ADR 0010: replica synchronisation mechanism
- [x] 1.3 ADR 0011: log structure and ordering guarantees
- [x] 1.4 ADR 0012: replica placement and infrastructure within the Learner Lab limits
- [x] 1.5 `api/openapi.yaml`: replica registration, `/internal/replication/*`, `/cluster/quorum`, `/cluster/shards/{id}/divergence`, new error codes, `X-Kv-Version`

## 2. Versioned storage and the log

- [x] 2.1 `storage.py`: versions, tombstones, table floors, `plan_write` / `read_op`, `Store` for single mode
- [x] 2.2 `replog.py`: append with fsync, checksum per line, replay at start (torn last line cut off, damage in the middle refused), read after a position, log ID
- [x] 2.3 `tests/test_units.py`: classes `Operations`, `Versions`, `ReplicationLogFile`

## 3. Replication

- [x] 3.1 `replica.py` leader: write lock, log, apply, wait for W − 1 confirmations, `503 WRITE_NOT_CONFIRMED`
- [x] 3.2 `replica.py` leader: `GET /internal/replication/log` with long polling and the checks from `design.md`
- [x] 3.3 `replica.py` follower: pull loop, batch fsync, retries, catch-up before registering, log ID adoption
- [x] 3.4 `ring.ShardRegistry`: replicas per shard, leader conflict, replica IDs up to N, stale and suspect replicas, round-robin order
- [x] 3.5 `quorum.py`: parallel reads, replacement and hedging, merge by version; coordinator writes to leaders
- [x] 3.6 `tests/test_http.py`: classes `ReplicatedMode` (every `kv-api` scenario on 2 × 3 replicas), `Routing`, `Replication`, `WeakQuorum`
- [x] 3.7 `merkle.py` and `GET /cluster/shards/{id}/divergence` (optional task); tests `MerkleCompare`, `Replication.test_divergence_endpoint`
- [x] 3.8 `scripts/run_local.sh` (7 processes), `scripts/kvctl.py` (status, fill, check, keys-on, divergence)

## 4. Infrastructure

- [x] 4.1 `iac/app.yaml`: six replicas, placement from ADR 0012, replication ingress rule, new tags, `Milestone` output
- [x] 4.2 `deploy/install.sh`: replica arguments, data directory
- [x] 4.3 `cfn-lint` clean (CloudShell); EC2 still refused an apostrophe in a rule description, fixed (`docs/m3/aws_checks.md`)
- [x] 4.4 Delete the M2 `capstone-app` stack; first M3 deploy; screenshots of stack events, instances, status files (guide, steps 4 to 6)

## 5. Pipeline

- [x] 5.1 `scripts/deploy.sh`: paths, milestone guard, YCSB binding reused from the bucket, wait for 6 replicas
- [x] 5.2 `scripts/wait_for_rollout.py`: replicas per shard, leaders, catching-up followers
- [ ] 5.3 `.github/workflows/m3-pipeline.yml`; `m2-pipeline.yml` no longer deploys
- [ ] 5.4 Green `test` job on the `lab-3` pull request; screenshot

## 6. Checks on AWS (evidence in `docs/m3/aws_checks.md`)

- [x] 6.1 Six replicas registered, leaders in different AZs
- [x] 6.2 Writes reach every replica (`kvctl.py status`, versions equal), reads spread over replicas (`/cluster/quorum`)
- [x] 6.3 One follower stopped: writes and reads work
- [x] 6.4 Both followers stopped: `503 WRITE_NOT_CONFIRMED`, reads `503`, other shard unaffected; after start the write appears
- [x] 6.5 Leader stopped: writes `503`, reads work
- [x] 6.6 Follower restarted: `entries_received` equals the missed range
- [x] 6.7 Data survives a reboot of every node and the end of a lab session
- [x] 6.8 Divergence check equal on both shards after the benchmark

## 7. Benchmark

- [x] 7.1 `bench/run_ycsb.sh` records replica state, read counts and a divergence check
- [x] 7.2 `bench/compare.py`
- [x] 7.3 Runs on AWS with the M2 parameters; keep `bench/raw/<run>/` (one valid run, two discarded: see `bench/results.md`)
- [x] 7.4 `bench/results.md`: comparison table and the explanation of the p99 change

## 8. Deliverables

- [x] 8.1 Root `README.md`: M3 section (bring up, verify, what changed)
- [x] 8.2 `docs/m3/aws_guide_uk.md`: step-by-step Learner Lab guide (console and CloudShell)
- [x] 8.3 `docs/m3/control_questions.md`
- [x] 8.4 `docs/m3/ai_critique.md`: transcript and 2–3 points accepted or refuted
