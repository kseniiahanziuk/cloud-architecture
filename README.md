# cloud-architecture

Capstone project for the Cloud Architectures course 2026/27: a light, DynamoDB-like key-value store, built over five milestones. All AWS work runs in the AWS Academy Learner Lab, region `us-east-1`.

| Milestone | Topic | Folder | Status |
|---|---|---|---|
| M1 | Infrastructure setup | [`capstone-m1/`](capstone-m1/) | done |
| M2 | Sharding the load | [`capstone-m2/`](capstone-m2/) | done |
| M3 | Replication | [`capstone-m3/`](capstone-m3/) | done |
| M4 | Monitoring and failures | — | not started |
| M5 | Preparing for production | — | not started |

## Milestone 1: infrastructure setup

### What is in the folder

| Path | Contents |
|---|---|
| `openspec/changes/setup-m1-infrastructure/` | OpenSpec change proposal, design, tasks and specs, written before the templates |
| `docs/adr/` | ADR 0001 (IaC tool: CloudFormation), 0002 (stack layout), 0003 (CIDR scheme) |
| `iac/network.yaml` | Network stack `capstone-network`: VPC `10.20.0.0/16`, two public and two private subnets in two AZs, Internet Gateway, route tables, S3 gateway endpoint, seven exports |
| `iac/iam-readonly.yaml` | View-only IAM policy and an assumable role; cannot be deployed in the Learner Lab because `iam:CreateRole` is refused |
| `iac/viewer-policy.json` | The same policy document as plain JSON, for the policy simulator |
| `role_dissection.md` | What `voclabs` and `LabRole` allow and deny, and how this was found out |
| `role_policy_creation.md` | The read-only policy and role: validation, simulation, the refused deployment |
| `vpc_creation.md` | Network deployment and verification, including a reachability test |
| `change_sets_and_drift.md` | Change sets and drift detection on the network stack |
| `quotas_and_budget.md` | Service quotas and Learner Lab limits for M2, M2 monthly budget against the $50 lab credit |
| `recreatability_test.md` | Tearing the network stack down and rebuilding it from the template |
| `ai_critique.md` | AI review of the architecture and my responses |
| `command_outputs/`, `images/` | Raw CLI sessions and console screenshots behind every document |

### How to bring it up

Requirements: an active Learner Lab session (Start Lab, green dot) and AWS CloudShell in `us-east-1`. CloudShell uses the console session (`voclabs`), so no credentials have to be copied. The AWS CLI and `cfn-lint` are preinstalled there.

1. In CloudShell, Actions → Upload file, and upload `capstone-m1/iac/network.yaml`, `iam-readonly.yaml` and `viewer-policy.json`. Then:

   ```bash
   mkdir -p ~/m1/iac && mv ~/network.yaml ~/iam-readonly.yaml ~/viewer-policy.json ~/m1/iac/
   cd ~/m1
   aws sts get-caller-identity          # must show assumed-role/voclabs/...
   ```

2. Validate and deploy the network stack:

   ```bash
   aws cloudformation validate-template --template-body file://iac/network.yaml
   cfn-lint iac/network.yaml
   aws cloudformation deploy --stack-name capstone-network --template-file iac/network.yaml
   ```

   Creation takes about a minute and ends with `Successfully created/updated stack - capstone-network`.

3. Optionally, try the IAM stack. It is expected to fail on `iam:CreateRole` and roll back; the failure is the evidence (see `role_policy_creation.md`):

   ```bash
   ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
   aws cloudformation create-stack --stack-name capstone-iam-readonly \
     --template-body file://iac/iam-readonly.yaml \
     --parameters ParameterKey=TrustedPrincipalArn,ParameterValue=arn:aws:iam::${ACCOUNT_ID}:root \
     --capabilities CAPABILITY_NAMED_IAM
   aws cloudformation wait stack-create-complete --stack-name capstone-iam-readonly   # fails: ROLLBACK_COMPLETE
   aws cloudformation delete-stack --stack-name capstone-iam-readonly
   ```

### How to verify it

```bash
VPC_ID=$(aws cloudformation list-exports --query "Exports[?Name=='capstone-VpcId'].Value" --output text)

# seven exports with the capstone- prefix
aws cloudformation list-exports --query "Exports[].[Name,Value]" --output table

# four subnets in two AZs; public ones assign public IPv4
aws ec2 describe-subnets --filters Name=vpc-id,Values=$VPC_ID \
  --query "sort_by(Subnets,&CidrBlock)[].[Tags[?Key=='Name']|[0].Value,CidrBlock,AvailabilityZone,MapPublicIpOnLaunch]" --output table

# public route table: local + 0.0.0.0/0 -> igw; private: local + S3 prefix list -> vpce, no default route
for RT in capstone-rt-public capstone-rt-private; do echo "== $RT"
  aws ec2 describe-route-tables --filters Name=vpc-id,Values=$VPC_ID Name=tag:Name,Values=$RT \
    --query "RouteTables[0].Routes[].[DestinationCidrBlock||DestinationPrefixListId,GatewayId]" --output table; done

# the stack matches its template
aws cloudformation detect-stack-drift --stack-name capstone-network
```

Expected results and a reachability test with two instances are in `vpc_creation.md`. In the console, VPC → Your VPCs → `capstone-vpc` → Resource map shows the whole topology.

### How to tear it down

```bash
aws cloudformation delete-stack --stack-name capstone-network
aws cloudformation wait stack-delete-complete --stack-name capstone-network
```

From M2 on, delete the application stack first: CloudFormation refuses to delete the network stack while another stack imports its exports.

The network stack has no hourly cost (VPC, subnets, route tables, Internet Gateway and the S3 gateway endpoint are free), so it can stay deployed between sessions.

### What changed since the previous milestone

This is the first milestone; everything in `capstone-m1/` is new. Results in short:

- Session role `voclabs` can create VPCs, launch small instances and create IAM policies, but cannot create IAM roles, use large instance types, use regions other than `us-east-1` and `us-west-2`, or read the lab's own policies.
- The network stack deploys in about a minute and was rebuilt from the template alone in 31 s of teardown and 31 s of creation, with nothing broken on the first attempt.
- No AWS quota limits M2; the Learner Lab limits (at most 9 running instances, 32 vCPUs) and the $50 budget do. M2 costs about $25 a month running 24/7 without a NAT gateway and about $58 with one.

Open items carried into M2 (from the ADRs and the AI review): a third subnet pair for the third AZ, the egress decision for the private subnets, and how the CI/CD pipeline gets credentials in the lab.

## Milestone 2: sharding the load

A coordinator routes every request by consistent hashing to one of two shards; shards register themselves with the coordinator over HTTP and send heartbeats. Everything is described in CloudFormation and delivered by one script, `capstone-m2/scripts/deploy.sh`, which the GitHub Actions pipeline also calls.

### What is in the folder

| Path | Contents |
|---|---|
| `openspec/changes/setup-m2-sharding/` | OpenSpec change proposal, design, tasks and specs, written before the code |
| `docs/adr/` | ADR 0004 (API protocol and format), 0005 (hash function and virtual nodes), 0006 (partition key strategy), 0007 (runtime and delivery to private subnets), 0008 (pipeline and rollout) |
| `api/openapi.yaml` | REST/JSON API: tables, items (`HEAD` = EXISTS, `PUT` = CREATE, `GET` = READ, `PATCH`, `DELETE`), partition query, `/cluster/*` |
| `app/kvstore/` | Python 3.9, standard library only: coordinator (single-node and sharded mode), shard, hash ring, HTTP server and client |
| `app/tests/` | 80 unit and HTTP tests (`python3 -m unittest discover -s tests`) |
| `iac/artifacts.yaml` | Stack `capstone-artifacts`: S3 bucket for release archives (`releases/<version>/`), node status (`status/`) and benchmark output (`bench/`) |
| `iac/app.yaml` | Stack `capstone-app`: coordinator, shard-a, shard-b (`t3.micro`, private subnets, shard-b in the second AZ), bench host (`t3.small`, public subnet), three security groups, launch template that installs the release on every boot |
| `deploy/` | `install.sh` (systemd units per role) and `report-status.sh` (status file every 30 s) |
| `scripts/` | `deploy.sh` (stacks, release upload, node restart, wait), `wait_for_rollout.py`, `run_local.sh`, `smoke_test.sh` |
| `bench/` | YCSB workload A, `run_ycsb.sh`, the Java binding `ycsb-binding/`, `results.md` and raw output in `raw/` |
| `tools/ring_sim.py` | Ring balance simulation behind ADR 0005 |
| `docs/m2/ai_critique.md` | AI review of the architecture and my responses |
| `command_outputs/`, `images/` | CloudShell and bench-host output and console screenshots behind every claim below |
| `../.github/workflows/m2-pipeline.yml` | `test` on every push and pull request; `deploy` on `main` when lab credentials are in the repository secrets |

### How to run it locally

```bash
cd capstone-m2
(cd app && python3 -m unittest discover -s tests)      # 80 tests
./scripts/run_local.sh &                                # coordinator :8080, shards :8081 and :8082
./scripts/smoke_test.sh http://127.0.0.1:8080
```

### How to bring it up in AWS

Requirements: an active Learner Lab session and AWS CloudShell in `us-east-1` (session role `voclabs`; no credentials are copied anywhere), the network stack from M1, and `kvstore-ycsb.jar` from the `ycsb-binding` artifact of a green `test` run.

1. Zip the code on the laptop and upload it to CloudShell together with the jar (Actions → Upload file):

   ```bash
   zip -r ~/Desktop/m2.zip capstone-m1/iac capstone-m2 -x '*.DS_Store' '*__pycache__*'
   ```

2. In CloudShell:

   ```bash
   mkdir -p ~/m2 && cd ~/m2 && unzip -q ~/m2.zip
   bash capstone-m2/scripts/deploy.sh m2-v1 ~/kvstore-ycsb.jar
   ```

   The script deploys `capstone-network` (no changes if it exists), `capstone-artifacts`, uploads the release to `releases/m2-v1/`, deploys `capstone-app` with `AppVersion=m2-v1`, reboots nodes that already exist, and waits until every node reports the version in `status/<node>.json`. It ends with `all nodes on m2-v1` and the coordinator's private URL. The first deployment took about 3 minutes from the first stack change to `all nodes on m2-v1` (`command_outputs/deploy-m2-v1.txt`, stack timestamps in `images/S04-stacks.png`).

3. A new version of the code: `bash capstone-m2/scripts/deploy.sh m2-v2 ~/kvstore-ycsb.jar`. A rollback to a release still in the bucket: `ROLLBACK=1 bash capstone-m2/scripts/deploy.sh m2-v1`. A template change is previewed with a change set first.

### How to verify it

From CloudShell, the stack outputs, instances, security groups and status files (full output in `command_outputs/verify-m2-v1.txt`):

```bash
BUCKET=$(aws cloudformation list-exports --query "Exports[?Name=='capstone-ArtifactBucket'].Value" --output text)
aws cloudformation describe-stacks --stack-name capstone-app --query "Stacks[0].Outputs" --output table
for n in coordinator shard-a shard-b bench; do aws s3 cp "s3://$BUCKET/status/$n.json" -; done
```

The coordinator and shards have no public address; requests go from the bench host (EC2 → `capstone-bench` → Connect → Session Manager, then `sudo -i`):

```bash
. /etc/profile.d/kvstore.sh; U=$KV_COORDINATOR_URL
/opt/kvstore/current/scripts/smoke_test.sh $U
curl -s "$U/cluster/route?table=users&pk=k2"; curl -s $U/cluster/ring; curl -s $U/cluster/shards
```

What the AWS run showed (2026-12-09):

| Check | Result | Evidence |
|---|---|---|
| Placement | coordinator and shard-a in `us-east-1a`, shard-b in `us-east-1b`; only the bench host has a public IP | `images/S07-instances.png` |
| Network access | shard port 8081 only from the coordinator's group; coordinator 8080 from the bench and shard groups; bench host: no inbound rules | `command_outputs/verify-m2-v1.txt`, `images/S08`–`S10` |
| Registration | both shards `up`, ring shares 0.4927 / 0.5073 | `images/S13-status-coordinator.png`, `command_outputs/demo.txt` |
| API | smoke test: every operation returns the expected status; compound key `orders(customer, order_no)` returns the partition sorted by sort key | `images/S14-demo1.png` |
| Shard failure | with shard-b stopped, its keys return `503 SHARD_UNAVAILABLE` and the others `200`; shard-b becomes `stale`, and `up` again after start, with its data gone (in-memory storage) | `images/S15`–`S17` |
| Coordinator restart | table catalog survives the reboot, both shards register again | `images/S18-coordinator-reboot.png` |
| Code update | `m2-v2` rolled out by reboot, all nodes on the new version about 2.5 minutes after the reboot, same instance IDs, new log line visible on the coordinator | `command_outputs/deploy-m2-v2.txt`, `images/S19`–`S21` |
| Template update | change set shows one `Modify` of `ArtifactBucket`, `Replacement: False`; tag added after execution | `images/S22`–`S24` |
| Rollback | back to `m2-v1` from the release already in S3; nodes reported it about 1.5 minutes after the reboot | `command_outputs/deploy-rollback-m2-v1.txt`, `images/S25-rollback-end.png` |

### Benchmark

On the bench host, `run_ycsb.sh <threads> <records> <operations>` creates a fresh `usertable`, loads it, runs workload A and copies the output to `s3://<bucket>/bench/<run>/`:

```bash
/opt/kvstore/current/bench/run_ycsb.sh 8 100000 200000
```

Baseline (workload A, 100 000 records, 200 000 operations, 8 threads): 1 520 ops/s in the run phase, READ p99 12.1 ms, UPDATE p99 12.5 ms, every operation `OK`; records split 49 091 / 50 909 between the shards. Throughput stops growing after 4 threads. Details, the thread-count trials and what is not yet explained are in `capstone-m2/bench/results.md`.

### How to tear it down

```bash
aws cloudformation delete-stack --stack-name capstone-app
aws cloudformation wait stack-delete-complete --stack-name capstone-app
BUCKET=$(aws cloudformation list-exports --query "Exports[?Name=='capstone-ArtifactBucket'].Value" --output text)
aws s3 rm s3://$BUCKET --recursive
aws cloudformation delete-stack --stack-name capstone-artifacts
```

Keep `capstone-network` for M3.

### What changed since the previous milestone

- New: the key-value store itself (coordinator, shards, consistent hashing ring with 128 virtual nodes per shard), its API specification, two new stacks (`capstone-artifacts`, `capstone-app`) on top of the M1 network, the deploy script and the GitHub Actions pipeline, the YCSB binding and the M2 baseline.
- The M1 network stack is unchanged. The M1 open items were resolved this way: private subnets reach S3 through the gateway endpoint and nothing else (no NAT gateway, ADR 0007); the pipeline tests on every pull request, while deployment runs `deploy.sh` with the lab session's credentials, because the lab cannot create a role for GitHub (ADR 0008); the third AZ is still not used.
- Open for M3: data lives in shard memory and is lost on restart; the 1 500 ops/s ceiling is on the server side (the bench host stays mostly idle), but whether the coordinator or the shards saturate first has not been measured.

## Milestone 3: adding durability with replication

Each of the two shards is now a replica set of three nodes: a leader and two followers. The leader appends every write to a replication log on its own disk and answers after one follower has stored it too (W = 2); the coordinator reads from two replicas and returns the newest version (R = 2), with reads spread over all three. Every replica rebuilds its records from its log when it starts, so data survives restarts, deploys and the end of a lab session. Step-by-step instructions for the Learner Lab, in Ukrainian, using only the AWS console and CloudShell: [`capstone-m3/docs/m3/aws_guide_uk.md`](capstone-m3/docs/m3/aws_guide_uk.md).

### What is in the folder

| Path | Contents |
|---|---|
| `openspec/changes/setup-m3-replication/` | OpenSpec change proposal, design, tasks and specs (`shard-replication` new; `kv-api`, `shard-routing`, `app-infrastructure`, `delivery-pipeline`, `benchmarking` modified) |
| `docs/adr/` | ADR 0009 (N = 3, W = 2, R = 2, how reads pick replicas), 0010 (replica synchronisation: leader's log, followers pull with long polling, acknowledgement by position), 0011 (log structure and ordering: JSON lines with CRC32 on each replica's disk, fsync, version = log position, tombstones), 0012 (placement and infrastructure within 9 instances) |
| `api/openapi.yaml` | M2 API plus replica registration, `/internal/replication/*`, `/cluster/quorum`, `/cluster/shards/{id}/divergence`, `X-Kv-Version`, new error codes |
| `app/kvstore/` | `storage.py` (versioned store), `replog.py` (the log file), `replica.py` (leader and follower), `quorum.py` (quorum reads), `merkle.py` (anti-entropy check), and the M2 modules adapted |
| `app/tests/` | 111 unit and HTTP tests, among them every M2 API scenario against 2 shards × 3 replicas, and the failure cases from `design.md` |
| `iac/app.yaml` | Stack `capstone-app`: coordinator, `shard-a-1` … `shard-b-3`, bench host (8 instances), replication ingress rule, `Milestone` output |
| `iac/artifacts.yaml` | unchanged from M2 |
| `deploy/` | `install.sh` starts a replica with its role, leader and data directory; `report-status.sh` unchanged |
| `scripts/` | `deploy.sh` (milestone guard, YCSB jar reused from the bucket, waits for 6 replicas), `wait_for_rollout.py`, `run_local.sh` (7 processes), `smoke_test.sh`, `kvctl.py` (status, fill, check, keys-on, divergence) |
| `bench/` | `run_ycsb.sh` (also records replica state, read spread and a divergence check), `compare.py` (M2 against M3 table), `results.md`, raw output in `raw/` (discarded runs in `raw/discarded/`), the unchanged YCSB binding |
| `command_outputs/`, `images/` | CloudShell and bench-host output and console screenshots behind every check in `docs/m3/aws_checks.md`; final status files of all nodes in `command_outputs/status-final/` |
| `docs/m3/` | `aws_guide_uk.md` (the guide), `aws_checks.md` (checks and evidence), `control_questions.md`, `ai_critique.md` |
| `../.github/workflows/m3-pipeline.yml` | `test` on every push and pull request touching `capstone-m3/`; `deploy` on `main` with lab credentials. `m2-pipeline.yml` keeps its tests and no longer deploys |

### How to run it locally

```bash
cd capstone-m3
(cd app && python3 -m unittest discover -s tests)     # 111 tests, about 30 s
KV_DATA=/tmp/kvdata ./scripts/run_local.sh &           # coordinator :8080, shard-a-1..3 :8081-8083, shard-b-1..3 :8084-8086
./scripts/smoke_test.sh http://127.0.0.1:8080
python3 scripts/kvctl.py fill demo 300 && python3 scripts/kvctl.py status && python3 scripts/kvctl.py divergence
```

Stop one replica process (`pkill -f "replica-id shard-a-2"`), write and read again, then start it with the command from `run_local.sh`: it receives only the entries it missed. Starting `run_local.sh` again with the same `KV_DATA` brings back all data.

### How to bring it up in AWS

From CloudShell, with the M1 network and the M2 artifacts stack in place and the M2 `capstone-app` stack deleted (M3 has 8 instances, M2 had 4; the lab allows 9):

```bash
mkdir -p ~/m3 && cd ~/m3 && unzip -q -o ~/m3.zip         # capstone-m1, capstone-m2, capstone-m3, uploaded via Actions → Upload file
bash capstone-m3/scripts/deploy.sh m3-v1 2>&1 | tee ~/m3/deploy-m3-v1.txt
```

It ends with `all nodes on m3-v1` once all six replicas are registered. Every step, with what to expect and what to screenshot, is in the guide, sections 1 to 6.

### How to verify it

From the bench host (Session Manager): `kvctl.py status` shows six replicas with their versions, lag and reads; the guide, sections 7 and 8, stops followers and leaders from the EC2 console and shows what writes and reads do in each case. All eleven checks were run on 2026-12-10; results and evidence: `capstone-m3/docs/m3/aws_checks.md`, `capstone-m3/command_outputs/`, `capstone-m3/images/`.

| Down in one shard | Writes | Reads |
|---|---|---|
| nothing | work | work, spread over 3 replicas |
| one follower | work | work |
| both followers | `503 WRITE_NOT_CONFIRMED` after 1 s (outcome unknown) | `503 QUORUM_NOT_REACHED` |
| the leader | `503` (no failover in M3) | work |

### Benchmark

`/opt/kvstore/current/bench/run_ycsb.sh 8 100000 200000` on the bench host, then `bench/compare.py` against the M2 baseline (guide, section 9). Result of the one valid run (2026-12-10): load 666 ops/s (M2: 1 405), run 920 ops/s (M2: 1 520); READ p99 25.6 ms (12.1), UPDATE p99 35.5 ms (12.5), INSERT p99 26.2 ms (14.1); every operation `OK`, replicas identical after the run. The coordinator is the busiest node and the one that ran out of CPU credits. Details and the two discarded runs: `capstone-m3/bench/results.md`.

### How to tear it down

`aws cloudformation delete-stack --stack-name capstone-app` (or CloudFormation → `capstone-app` → Delete). The replicas' logs are deleted with their instances. Keep `capstone-network` and `capstone-artifacts`.

### What changed since the previous milestone

- New: replica sets of three per shard, the replication log on every replica, leader acknowledgement after W = 2, quorum reads with R = 2, catch-up of restarted and empty followers, versions and tombstones, a Merkle-tree divergence check, `kvctl.py`, ADRs 0009 to 0012.
- Changed: the application stack (8 instances instead of 4, replication ingress rule, new tags), `deploy.sh` and the rollout wait, the pipeline (`m3-pipeline.yml`; `m2-pipeline.yml` no longer deploys), the benchmark script. The API is the same for clients, plus `X-Kv-Version` and the new `503` codes.
- Unchanged: the M1 network, the artifacts bucket, the ring and routing key, the runtime and boot sequence.
- M2 open item answered: shard data no longer disappears on restart. Still open: whether the coordinator or the shards saturate first (the M3 benchmark records CPU of both); failover and conflict resolution are M4.
