## ADDED Requirements

### Requirement: VPC with public and private subnets
The project SHALL create a VPC with two public and two private subnets, one of each kind in each of two Availability Zones.

#### Scenario: Public subnets route to the internet
- **WHEN** the network stack is deployed
- **THEN** the route table of each public subnet contains `0.0.0.0/0` targeting the Internet Gateway

#### Scenario: Private subnets are internal only
- **WHEN** the network stack is deployed
- **THEN** the route table of the private subnets contains no route to an Internet Gateway or NAT gateway

#### Scenario: Private subnets reach S3 without the internet
- **WHEN** the network stack is deployed
- **THEN** an S3 gateway endpoint is associated with the private route table

### Requirement: Network as an IaC stack
The network resources SHALL be defined in a single CloudFormation template that deploys into an empty account without hardcoded resource IDs or Availability Zone names.

#### Scenario: Deploy from template alone
- **WHEN** `iac/network.yaml` is deployed with default parameters
- **THEN** the stack reaches CREATE_COMPLETE with no manual steps

### Requirement: Network exports
The network stack SHALL export the VPC ID and every subnet ID under stable export names.

#### Scenario: IDs are importable
- **WHEN** the network stack is deployed
- **THEN** the exports are listed in CloudFormation Exports and can be read by another stack with `Fn::ImportValue`
