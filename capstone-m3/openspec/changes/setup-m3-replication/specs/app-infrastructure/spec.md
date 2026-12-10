## MODIFIED Requirements

### Requirement: Application stack
The `capstone-app` stack SHALL run one coordinator, six replicas (`shard-a-1`…`shard-b-3`) and the bench host, at most 8 instances, from one launch template whose user data does not change between deploys. Each shard SHALL have replicas in both private subnets, and the two leaders SHALL be in different subnets.

#### Scenario: Placement
- **WHEN** the stack is deployed
- **THEN** the EC2 console shows shard-a-1, shard-a-3, shard-b-2 and the coordinator in us-east-1a, shard-a-2, shard-b-1 and shard-b-3 in us-east-1b, and only the bench host has a public IP

### Requirement: Replication traffic
Replicas SHALL accept port 8081 from the coordinator and from other replicas only.

#### Scenario: Security group rules
- **WHEN** the replica security group is inspected
- **THEN** it has exactly two inbound rules on 8081: from the coordinator's group and from itself

### Requirement: Durable replica data
A replica's log SHALL be on the instance's EBS volume, so that it survives reboot and stop/start.

#### Scenario: Lab session ends
- **WHEN** the Learner Lab session ends and a new one starts
- **THEN** all eight instances run again, every replica has its previous last version, and records written in the previous session can be read

### Requirement: Milestone guard
The stack SHALL export its milestone as an output, and `deploy.sh` SHALL refuse to update a `capstone-app` stack of another milestone.

#### Scenario: M2 stack still there
- **WHEN** `deploy.sh` runs while the M2 `capstone-app` stack exists
- **THEN** it stops before changing anything and prints the commands to delete it
