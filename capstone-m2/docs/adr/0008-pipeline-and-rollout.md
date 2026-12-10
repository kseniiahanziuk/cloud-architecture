# ADR 0008: CI/CD pipeline and how a new version reaches the nodes

## Context

M2 asks for a pipeline that deploys infrastructure updates through IaC and application updates, and which later milestones keep using. Facts that constrain it:

- The repository is on GitHub (`kseniiahanziuk/cloud-architecture`).
- Learner Lab credentials are temporary (access key, secret key, session token) and change every session. No IAM user or OIDC role can be created (`iam:CreateRole` is denied, M1), so a pipeline cannot hold long-lived AWS credentials.
- The nodes are in private subnets. Neither the pipeline nor I can open a connection to them, and they cannot reach Systems Manager (M1 showed the private test instance never registered).
- Instances must be created with a static user data script if the next deploy is not to depend on cloud-init: cloud-init runs user data once per instance, so changing user data in the template only stops and starts the instance without running the new script.
- The artifacts bucket must exist, and the release must be in it, before an instance boots and tries to download it.

## Options considered

**Where the pipeline runs**

- *GitHub Actions with the lab credentials as repository secrets.* The code is already there; the three secrets are pasted at the start of each lab session. Nothing to create in AWS.
- *CodePipeline and CodeBuild in the lab account.* Native, but both need a service role. `LabRole` cannot be that role: its trust policy lists many services, but neither `codebuild.amazonaws.com` nor `codepipeline.amazonaws.com` (`capstone-m1/command_outputs/role_dissection/labrole-get-role.json`), and the source would need a connection to GitHub, which is another resource to set up per account.

**How a node learns which version to run**

- *Version in user data.* Changing it changes the launch template or instance, which either replaces the instance or restarts it without re-running user data. Rejected.
- *A `current` pointer object in S3.* Simple, but the deployed version is then not in the template, so a change set or drift detection cannot show it.
- *An instance tag `KvVersion` set from the stack parameter `AppVersion`, read by the node from the instance metadata service at every boot.* Tag changes update in place with no interruption. The version is in the stack parameters, visible in the console and in change sets. Requires `InstanceMetadataTags: enabled` in the launch template. The same mechanism carries the role, shard ID, coordinator URL and bucket name.
- *SSM Run Command to update nodes in place.* Private nodes are not reachable by SSM without interface endpoints (ADR 0007).
- *Replace instances on every deploy.* Slower (new instances, about 1 to 2 minutes each), and a replaced coordinator gets a new private IP, which then has to propagate to the shards.

**How the pipeline knows the rollout worked**

It cannot call the nodes. Options: read the console output (`ec2 get-console-output`, slow to update and truncated), or have each node write a status file to the artifacts bucket. The node can reach S3 and `LabRole` allows `s3:PutObject` (M1).

## Decision

- GitHub Actions workflow `.github/workflows/m2-pipeline.yml` with two jobs.
  - `test`, on every push and pull request: unit and HTTP tests on Python 3.9, `cfn-lint` on all templates, Maven build of the YCSB binding and a short YCSB load and run against a local coordinator; the binding jar is kept as a workflow artifact.
  - `deploy`, after `test`, only on `main` (push or manual start), one run at a time, skipped with a notice if the AWS secrets are missing. It runs `scripts/deploy.sh`, which a manual deploy runs too, so the two cannot differ. Steps:
    1. deploy `capstone-network` from `capstone-m1/iac/network.yaml` (no change expected);
    2. deploy `capstone-artifacts` (the bucket);
    3. pack the release archive from the checked-out commit and upload it with the YCSB jar to `releases/<git-sha>/`;
    4. deploy `capstone-app` with `AppVersion=<git-sha>` (this changes only the instance tags when the template did not change);
    5. reboot the instances that existed before step 4 (start them if the lab stopped them), so they boot into the new version; new instances already boot into it;
    6. wait until every node's `status/<node>.json` reports the new version, a report time after step 4 and a healthy service, and until the coordinator reports both shards registered; fail after 10 minutes.
  - Every `aws cloudformation deploy` uses `--no-fail-on-empty-changeset`, so an application-only change passes through the stacks as "no changes".
- Stack layout becomes four stacks (ADR 0002 planned three): `capstone-network` (M1), `capstone-iam-readonly` (M1, not deployable), `capstone-artifacts` and `capstone-app`. The bucket is separate so it exists before the first instance boots and survives deleting the app stack.
- Rollback: start the workflow by hand with the input `version` set to an earlier commit SHA whose release is still in the bucket.

## Consequences

- The pipeline works only while a lab session is active and its secrets are current. At the start of a session the three secrets are replaced; a run with expired secrets fails at the first AWS call with `ExpiredToken`.
- A deploy reboots all nodes at once, and shard data is in memory (M2 has no durability), so every deploy empties the store. The table catalog survives because the coordinator writes it to disk. Rolling one node at a time only makes sense once replicas exist (M3).
- The deployed version is visible in three places: the `AppVersion` stack parameter, the `KvVersion` tag on each instance, and each node's `/health` and status file.
- Each node writes two small S3 objects every 30 seconds. With 4 nodes that is about 960 PUT requests an hour, roughly half a cent per lab hour at the S3 Standard price of $0.005 per 1 000 PUT requests in us-east-1 (checked 2026-12-10).
- The coordinator's private IP is passed to the shards through a tag. If the coordinator is ever replaced, CloudFormation updates the shards' tag, and the shards pick it up at their next boot; the pipeline's reboot step covers that.

## Where it lives

- `.github/workflows/m2-pipeline.yml`
- `capstone-m2/iac/artifacts.yaml`, `capstone-m2/iac/app.yaml` (tags, launch template `MetadataOptions`, user data)
- `capstone-m2/scripts/deploy.sh` (steps 1 to 5; the same script runs in the pipeline and by hand), `capstone-m2/scripts/wait_for_rollout.py` (step 6)
- `capstone-m2/deploy/report-status.sh`

## To verify

- `InstanceMetadataTags` works with `LabInstanceProfile` instances. Verified 2026-12-09: `curl` of `/latest/meta-data/tags/instance/KvRole` on the benchmark host returns `bench` (`command_outputs/demo.txt`).
- `ec2:RebootInstances` and `ec2:StartInstances` are allowed for the session role. Verified 2026-12-09 with `deploy.sh` run from CloudShell as `voclabs`: the update to `m2-v2` and the rollback rebooted all four nodes (`command_outputs/deploy-m2-v2.txt`, `deploy-rollback-m2-v1.txt`); stop and start of shard-b worked from the console. A run from GitHub Actions has not been made.
