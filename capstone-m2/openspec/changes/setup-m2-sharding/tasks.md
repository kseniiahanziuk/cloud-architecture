## 1. Decisions (before any code)

- [x] 1.1 Run `tools/ring_sim.py`; its table goes into ADR 0005
- [x] 1.2 ADR 0004: API protocol and format
- [x] 1.3 ADR 0005: hash function and number of virtual nodes
- [x] 1.4 ADR 0006: partition key strategy
- [x] 1.5 ADR 0007: runtime, packaging and delivery to private subnets
- [x] 1.6 ADR 0008: CI/CD pipeline and rollout
- [x] 1.7 Write `api/openapi.yaml` from ADR 0004 (spec before handlers)

## 2. Core library

- [x] 2.1 `tables.py`: table definition and key validation, canonical numbers, routing key
- [x] 2.2 `ring.py`: `hash64`, `HashRing` (determinism, balance bound, minimal movement)
- [x] 2.3 `storage.py`: in-memory store and `apply`, the eight operations
- [x] 2.4 `tests/test_units.py` for 2.1–2.3

## 3. Coordinator, single-node mode

- [x] 3.1 `httpserver.py`: error types, routing table, JSON in/out, keep-alive
- [x] 3.2 `tables.Catalog`: tables, persisted to a JSON file
- [x] 3.3 `coordinator.py` public routes with a local backend
- [x] 3.4 `tests/test_http.py` against single mode: every `kv-api` scenario

## 4. Sharding

- [x] 4.1 `shard.py`: internal API and heartbeat thread
- [x] 4.2 `ring.ShardRegistry`: registration, heartbeat, ring rebuild, stale marking
- [x] 4.3 `client.py`: keep-alive client with the one-retry rule from `design.md`
- [x] 4.4 Coordinator sharded backend; `/cluster/*` routes
- [x] 4.5 `tests/test_http.py`: placement on owning shard, registration, coordinator restart, shard down, no shards
- [x] 4.6 Run `kv-api` scenarios against sharded mode as well
- [x] 4.7 `scripts/run_local.sh` to bring up 1 coordinator + 2 shards locally; `scripts/smoke_test.sh`

## 5. Infrastructure

- [x] 5.1 `iac/artifacts.yaml` (bucket, export)
- [x] 5.2 `iac/app.yaml` (security groups, launch template with static user data and metadata tags, 4 instances, outputs)
- [x] 5.3 `deploy/install.sh` (writes the systemd units for the node's role), `deploy/report-status.sh`
- [ ] 5.4 `cfn-lint` clean on all templates
- [ ] 5.5 First deploy; record stack events and status files

## 6. Pipeline

- [x] 6.1 `scripts/deploy.sh` (used by the pipeline and by hand), `scripts/wait_for_rollout.py`
- [x] 6.2 `.github/workflows/m2-pipeline.yml`: `test` and `deploy` jobs
- [ ] 6.3 Secrets set; run on `main`; screenshot of the Summary
- [ ] 6.4 Application-only change: stacks unchanged, nodes on new version
- [ ] 6.5 Template change (for example a tag): stack updated, instances kept
- [ ] 6.6 Manual rollback run with an earlier `version`

## 7. Benchmark

- [x] 7.1 YCSB binding (`bench/ycsb-binding`), built and run against a local coordinator in CI
- [x] 7.2 `bench/workloada` and `bench/run_ycsb.sh`
- [x] 7.3 Run on AWS from the bench host; keep `bench/raw/<run>/`
- [x] 7.4 Fill in `bench/results.md` (baseline for M3 and M5)

## 8. Deliverables

- [x] 8.1 README: bring-up, verification, changes since M1
- [ ] 8.2 AI critique of the architecture with 2–3 points accepted or refuted (`docs/m2/ai_critique.md`)
- [x] 8.3 Check every claim marked for verification after the AWS run (the ADRs carry no status field)
- [ ] 8.4 Archive the OpenSpec change
