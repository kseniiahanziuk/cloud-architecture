## Why

Milestone 1 of the Cloud Architectures capstone lays the infrastructure that the key-value store will run on from Milestone 2 onward. Nothing exists yet: no IaC tool, no network, no record of what the sandbox permits.

All work runs in the AWS Academy Learner Lab, region `us-east-1`. Three properties of this environment shape the change:

- The console and CLI session runs as an assumed role created by the lab (expected `voclabs`; TODO(verify) with `sts get-caller-identity` or the account menu). A separate pre-created role, `LabRole`, exists for AWS services to assume. IAM write actions are expected to be refused, so the read-only policy and the assumable role can only be delivered as IaC templates.
- Resources persist between lab sessions, while credentials change every session. The network stack can stay deployed, but everything must still be reproducible from the repository.
- The lab has a fixed credit budget (TODO(verify): amount shown in the lab panel), which every later milestone draws from.

## What Changes

- Document what the session role and `LabRole` allow and deny, and how each finding was obtained (console, CLI, IAM policy simulator, Learner Lab README).
- Add a CloudFormation template with a customer-managed IAM policy that grants only view access, plus a role carrying that policy and assumable by another principal. Attempt to deploy it, record the refusal, and explain what the template would do.
- Add a network stack: VPC, two public subnets with a route to an Internet Gateway, two private subnets with no internet route, and an S3 gateway endpoint for the private subnets. The stack exports the VPC and subnet IDs.
- Demonstrate a change set and drift detection on the network stack.
- Record the service quotas and Learner Lab limits that can constrain Milestone 2.
- Estimate the monthly cost of Milestone 2 with two shards and compare it with the lab budget.
- Tear the network stack down, rebuild it from IaC alone, and record the duration and any failures.

## Out of scope

- Application code, the coordinator, the shards and the API (Milestone 2).
- CI/CD pipeline (Milestone 2).
- NAT gateway or interface endpoints. Private-subnet egress is reconsidered in Milestone 2 once the compute model is chosen.
- Deploying the IAM policy or role by any workaround. The refusal is the expected result.

## Decisions required before implementation (ADRs)

- ADR 0001: choice of IaC tool
- ADR 0002: stack layout
- ADR 0003: CIDR addressing scheme

Template work does not start until these three ADRs are written.

## Capabilities

### New Capabilities

- `sandbox-iam`: role analysis, read-only policy and assumable role in IaC.
- `network`: VPC with public and private subnets as a CloudFormation stack.
- `infra-operations`: change sets, drift detection, quota review, Milestone 2 budget, recreatability.

## Impact

- New templates: `iac/iam-readonly.yaml`, `iac/network.yaml`.
- New documents under `docs/m1/`: role analysis, IAM refusal evidence, network verification, quotas, budget, recreatability, AI critique transcript.
- New ADRs under `docs/adr/`.
- README sections: how to bring the stack up, how to verify it, what changed (initial milestone).
- AWS resources: the network stack only. It has no hourly charge while idle, so it may stay deployed between sessions.
