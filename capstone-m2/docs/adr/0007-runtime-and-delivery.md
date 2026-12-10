# ADR 0007: Runtime, packaging and delivery to private subnets

## Context

The coordinator and the shards run in the private subnets of `capstone-network`. Those subnets have only the `local` route and the S3 gateway endpoint (ADR 0003, M1). M1 deferred the egress question to M2 and estimated the options (`capstone-m1/quotas_and_budget.md`): a NAT gateway would cost about $33 a month whether used or not, which is two thirds of the $50 budget for four milestones.

So a private node can reach S3 and nothing else on the internet. It cannot reach PyPI, Docker Hub, GitHub, or AWS APIs other than S3 (Systems Manager, CloudWatch and ECR need interface endpoints, $0.01 an hour per endpoint per AZ in us-east-1, about $7.30 a month, plus data processing; checked 2026-12-10).

The application code is Python (`openspec/config.yaml`). The Amazon Linux 2023 AMI ships `python3` (3.9.25 on `ami-03131b864b200af53`, the AL2023 image the stack resolved on 2026-12-09; reported by `/health` on every node) and AWS CLI v2. Its package repositories are hosted in S3, so `dnf` would also work through the gateway endpoint, but PyPI does not.

## Options considered

**Python standard library only, release as a tarball in S3.** `http.server.ThreadingHTTPServer`, `http.client`, `json`, `hashlib`, `threading` cover an HTTP API, a connection-reusing client and the ring. The node downloads one archive with `aws s3 cp` and runs it with the system `python3`. Nothing to install. Costs: routing, request parsing and error mapping are written by hand (about 300 lines), and the server uses a thread per connection, so throughput is limited by the GIL and by thread switching on a 2-vCPU `t3.micro`.

**FastAPI or aiohttp, with dependencies vendored into S3.** The pipeline would `pip download` wheels for the node's exact Python version and architecture and the node would install them with `pip install --no-index`. Gives validation, async I/O and generated OpenAPI. But `pydantic-core` and similar packages are compiled, so the wheels must match the AMI's Python version exactly, and a framework upgrade that drops Python 3.9 breaks the deploy. Generated OpenAPI also turns "spec before code" around.

**Containers on EC2 or ECS.** The image would be built in CI and pulled from ECR. `LabRole` can pull from ECR (`AmazonEC2ContainerRegistryReadOnly`, M1), but a private subnet needs the `ecr.api` and `ecr.dkr` interface endpoints (plus S3 for layers), about $14 a month for the two in one AZ, or a NAT gateway. Docker itself would come from the AL2023 repositories.

**Lambda.** No servers, but shards hold records in memory, and Lambda instances are created and discarded by the platform, so an in-memory shard does not survive. The data would have to move to DynamoDB, which defeats the point of building one.

**NAT gateway.** Solves every install problem at about $33 a month (M1 estimate). Rejected on budget.

## Decision

- Nodes run the system `python3` with the standard library only. The code targets Python 3.9 (no `match`, no `X | Y` type unions evaluated at run time).
- One package, `kvstore`, started as `python3 -m kvstore coordinator ...` or `python3 -m kvstore shard ...`.
- The pipeline packs the package plus the boot and service files into `release.tar.gz` and uploads it to `s3://capstone-artifacts-<account-id>/releases/<git-sha>/`. A node downloads the version named in its instance tag (ADR 0008) through the S3 gateway endpoint.
- Processes run under systemd as an unprivileged `kvstore` user and restart on failure. Logs go to the journal; the last lines are copied to S3 next to the node's status file, because the private nodes cannot reach Session Manager or CloudWatch.
- Development and CI run the same code on Python 3.9; the tests use only `unittest`.

## Consequences

- Deployment needs nothing from the internet, and the release archive is about 25 KB.
- Throughput is bounded by CPython. The M2 baseline will show it; if it limits later milestones, the options are more coordinator processes behind a load balancer, or one of the rejected stacks with an ADR that supersedes this one.
- Errors in the hand-written HTTP layer are my responsibility; the integration tests start real servers on local ports to cover it.
- No NAT gateway, so no cost when idle beyond EBS volumes.
- The launch template sets T3 CPU credits to `standard` (T3 defaults to `unlimited`, where bursting above the baseline is billed on top of the hourly price). The cost stays predictable for the $50 budget; the price is that a node out of credits runs at its baseline (10 % per vCPU on `t3.micro`), which the benchmark must report if it happens.
- The benchmark host is in a public subnet with a public IPv4 address, so it can install Java (`dnf`) and is reachable through Session Manager. It is the only way into the VPC.

## Where it lives

- `capstone-m2/app/kvstore/` (whole package)
- `capstone-m2/scripts/deploy.sh` (`package_release`: what goes into the archive and with which permissions)
- `capstone-m2/deploy/install.sh` (writes the systemd units for the node's role), `report-status.sh`
- `capstone-m2/iac/app.yaml` (launch template user data: download and install on every boot)

## To verify

- Python version on the AL2023 AMI resolved by the stack. Verified 2026-12-09: `python_version` 3.9.25 in `status/coordinator.json` (`images/S13-status-coordinator.png`).
- `aws s3 cp` from a private node works through the gateway endpoint with `LabInstanceProfile`. Verified 2026-12-09: the three private nodes downloaded the release and uploaded their status files (`images/S03-deploy-v1-end.png`, `command_outputs/verify-m2-v1.txt`).
