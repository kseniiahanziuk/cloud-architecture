## Why

Milestone 1 left a network (`capstone-network`: VPC `10.20.0.0/16`, two public and two private subnets, an S3 gateway endpoint, no NAT) and no application. Milestone 2 introduces horizontal sharding: a coordinator that owns the public API and routes each record to one of several shards by hashing its partition key on a consistent hashing ring.

Constraints carried over from M1 that shape this change:

- Private subnets have no route to the internet. Anything a private instance needs must come from S3 through the gateway endpoint, or already be on the AMI (`capstone-m1/quotas_and_budget.md`, section 1).
- Instances must use `LabInstanceProfile` (`LabRole`); IAM roles cannot be created.
- Budget: $50 for M2 to M5. The M1 estimate for this topology is about $4.67 a month in lab hours without NAT.
- Credentials change every lab session, which affects the CI/CD pipeline.

## What Changes

- An API specification (OpenAPI 3, REST + JSON) for registering tables (partition key, optional sort key) and for CRUD on records: CREATE (put), READ, EXISTS, UPDATE (partial), DELETE, plus a partition query on the sort key, shard registration and health.
- A Python package `kvstore` with two roles from one code base:
  - coordinator, in `single` mode (stores records itself) or `sharded` mode (routes to shards);
  - shard, which stores records in memory and registers itself with the coordinator at start, then re-registers on a fixed interval (heartbeat).
- A consistent hashing ring (64-bit BLAKE2b, 128 virtual nodes per shard) used for both writes and reads.
- A CloudFormation stack for the artifacts bucket and one for the application (coordinator, two shards, a benchmark host), importing the M1 network exports.
- A GitHub Actions pipeline: tests and template lint on every push; on `main`, deploy the network, artifacts and app stacks, upload the release, roll the nodes to it and wait until every node reports the new version.
- A YCSB binding for the REST API and a benchmark procedure; the numbers from the first AWS run become the baseline for M3 and M5.

## Out of scope

- Durability. Records live in shard memory; a shard restart or a deploy loses that shard's records. Replication is Milestone 3.
- Rebalancing. Adding a shard changes key ownership on the ring, but existing keys are not migrated; they become unreachable until M5 adds migration. The demo adds shards only to an empty store or shows the effect on purpose.
- Range scans across shards (YCSB workload E). Hash partitioning does not keep key order across shards.
- Authentication and TLS on the API. The coordinator is reachable only from inside the VPC (security groups).
- High availability of the coordinator. It is a single instance; how it would scale is answered in the design, not built.
- NAT gateway or interface endpoints.

## Decisions required before implementation (ADRs)

Mandatory for M2:

- ADR 0004: API protocol and format
- ADR 0005: hash function and number of virtual nodes
- ADR 0006: partition key strategy

Also needed before code, because they decide what the code and templates look like:

- ADR 0007: runtime, packaging and delivery to private subnets (Python standard library, release from S3)
- ADR 0008: CI/CD pipeline and how deployed versions reach the nodes

No implementation task starts until these five ADRs are written.

## Capabilities

### New Capabilities

- `kv-api`: table registration and record operations, as seen by a client.
- `shard-routing`: ring, shard registration and request routing inside the coordinator.
- `app-infrastructure`: artifacts and application stacks, boot sequence of the nodes.
- `delivery-pipeline`: test, lint, deploy and rollout verification.
- `benchmarking`: YCSB binding and the M2 baseline.

### Modified Capabilities

- `network` (M1): unchanged template; the app stack imports its exports. Listed so the dependency is explicit.

## Impact

- New: `capstone-m2/api/openapi.yaml`, `capstone-m2/app/kvstore/`, `capstone-m2/app/tests/`, `capstone-m2/iac/artifacts.yaml`, `capstone-m2/iac/app.yaml`, `capstone-m2/deploy/`, `capstone-m2/scripts/`, `capstone-m2/bench/`, `.github/workflows/m2-pipeline.yml`.
- New ADRs 0004 to 0008 under `capstone-m2/docs/adr/`.
- AWS: one S3 bucket, three `t3.micro` and one `t3.small` instance, four security groups, one launch template. No NAT gateway.
- GitHub: three repository secrets with the lab credentials, refreshed every session.
