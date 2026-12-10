## ADDED Requirements

### Requirement: Artifacts bucket stack
An S3 bucket for releases and node status SHALL be defined in its own stack (`capstone-artifacts`), with public access blocked, and exported for other stacks.

#### Scenario: Bucket exported
- **WHEN** `capstone-m2/iac/artifacts.yaml` is deployed
- **THEN** the export `capstone-ArtifactBucket` names the bucket

### Requirement: Application stack
The application stack (`capstone-app`) SHALL import the M1 network exports and the bucket export, and create a coordinator and two shards in the private subnets and a benchmark host in a public subnet, using `LabInstanceProfile`.

#### Scenario: Private placement
- **WHEN** the stack is deployed
- **THEN** the coordinator and both shards have no public IP and are in `capstone-private-a` / `capstone-private-b`

#### Scenario: Shards in two AZs
- **WHEN** the stack is deployed
- **THEN** `shard-a` and `shard-b` are in different Availability Zones

#### Scenario: Least-privilege network access
- **WHEN** security groups are inspected
- **THEN** shards accept TCP 8081 only from the coordinator's security group, the coordinator accepts TCP 8080 only from the bench host's and the shards' security groups, and the bench host accepts no inbound traffic

### Requirement: Boot from S3 only
A node SHALL obtain its code from the artifacts bucket through the S3 gateway endpoint, without internet access, on every boot, choosing the version from its `KvVersion` tag.

#### Scenario: Version follows the tag
- **WHEN** the `AppVersion` parameter changes and the node reboots
- **THEN** the node runs the release of the new version and reports it in its status file

#### Scenario: Status published
- **WHEN** a node is running
- **THEN** `status/<node>.json` and `status/<node>.log` in the bucket are refreshed at least every minute
