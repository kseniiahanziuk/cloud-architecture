# ADR 0001: Choice of IaC tool

- Status: Accepted (2026-11-07, after deployment and the recreatability test)
- Date: 2026-10-31

## Context

All infrastructure must be described as code and rebuilt from the repository alone (Milestone 1 recreatability task). From Milestone 2 the same definitions are deployed by a CI/CD pipeline.

Constraints from the AWS Academy Learner Lab:

- Credentials are temporary and change every session. A pipeline will need them refreshed by hand.
- IAM write actions are expected to be refused, so a tool must not require creating its own roles to run.
- The budget is fixed, so tooling that creates extra billable resources is a cost.
- The milestone asks about change sets and drift detection.

## Options considered

**AWS CloudFormation (YAML).** Native service, listed in the Learner Lab README as usable. State is kept by AWS, so there is no state file to store or lock. Change sets and drift detection are built in. Failed deployments roll back automatically and leave an event log, which is useful evidence when IAM calls are refused. Downsides: AWS-only, verbose, limited abstraction (no loops without macros).

**Terraform.** Mature, multi-cloud, readable plans. Requires a state backend: local state ties the project to one laptop, remote state needs an S3 bucket and locking set up before anything else, and the pipeline needs access to it. Drift is visible through `terraform plan` but the course question is phrased in CloudFormation terms. Multi-cloud portability is not a requirement here.

**AWS CDK (Python).** Real programming language and same language as the application. Synthesises to CloudFormation, so the engine is the same. Its standard bootstrap stack creates IAM roles, which the sandbox is expected to refuse; working around that means customising the synthesizer to use `LabRole`, which is extra machinery to explain at every defense.

**Console clicks.** Rejected: cannot prove recreatability.

## Decision

AWS CloudFormation with YAML templates.

## Consequences

- Nothing to host for state; a fresh session needs only console access or new CLI credentials.
- Change sets (preview before update) and drift detection (comparison after the fact) can be demonstrated directly.
- Templates are verbose. Repetition (two public, two private subnets) is written out by hand.
- Cross-stack references use `Outputs`/`Export` and `Fn::ImportValue` (see ADR 0002).
- Validation without deployment: template upload in the console and `cfn-lint` locally.
- If the project later needs logic that YAML cannot express, CDK can be adopted on top of the same engine; this ADR would then be superseded.

## Where it lives

- `iac/network.yaml`
- `iac/iam-readonly.yaml`

## Verified in the lab

- CloudFormation creates non-IAM resources in this lab: `capstone-network` reached `CREATE_COMPLETE` with all 15 resources ([vpc_creation.md](../../vpc_creation.md)), and was deleted and recreated from the template alone in about a minute in total ([recreatability_test.md](../../recreatability_test.md)).
- CloudFormation runs with the caller's permissions, not with a service role: the stacks were created without `--role-arn`, and the `CREATE_FAILED` event of `capstone-iam-readonly` names `assumed-role/voclabs/...` as the identity that was refused `iam:CreateRole` ([role_policy_creation.md](../../role_policy_creation.md)).
- Change sets and drift detection both work for `voclabs` ([change_sets_and_drift.md](../../change_sets_and_drift.md)).

