# ADR 0002: Stack layout

- Status: Accepted (2026-11-07, after deployment and the recreatability test)
- Date: 2026-10-31

## Context

Milestone 1 creates network resources and IAM templates. From Milestone 2 there will be application resources (coordinator, shards) that change on most commits, while the network rarely changes. The IAM template cannot be deployed in the Learner Lab at all.

Resources persist between lab sessions, so the network can stay up while the application is redeployed.

## Options considered

**One stack for everything.** One deploy, one delete. Every application update touches the stack that owns the VPC, a failed update rolls back alongside network resources, and the IAM resources (which always fail here) would block the whole stack.

**Separate stacks with IDs passed as parameters.** Decoupled, but VPC and subnet IDs change on every recreation, so someone has to copy them by hand or the pipeline has to look them up.

**Separate stacks linked by exports.** The network stack exports its IDs; other stacks read them with `Fn::ImportValue`. IDs stay current after recreation. CloudFormation refuses to delete or change an export while another stack imports it.

**Nested stacks.** A parent stack with network and app as children. Keeps one entry point, but child templates must be uploaded to S3 first, and a failure in one child rolls back the parent.

## Decision

Three independent stacks, linked by exports:

| Stack | Template | Contents | Deployed in M1 |
|---|---|---|---|
| `capstone-network` | `iac/network.yaml` | VPC, subnets, IGW, route tables, S3 gateway endpoint; exports IDs | yes |
| `capstone-iam-readonly` | `iac/iam-readonly.yaml` | read-only policy, assumable role | attempted, expected to fail |
| `capstone-app` | added in M2 | coordinator, shards, security groups | no |

## Consequences

- An application deploy cannot change or roll back the network.
- The IAM stack's failure does not affect the network.
- Deploy order: network, then app. Delete order: app, then network; deleting the network while the app imports its exports fails. This order goes into the recreatability procedure and later into the pipeline.
- Renaming or removing an export requires updating the importing stack first.
- Export names are prefixed `capstone-` to stay unique in the account.

## Where it lives

- `iac/network.yaml` (`Outputs` section with `Export`)
- `iac/iam-readonly.yaml`
- M2: `iac/app.yaml` with `Fn::ImportValue`

## Verified in the lab

- The seven exports appear under CloudFormation → Exports with the `capstone-` names ([vpc_creation.md](../../vpc_creation.md)).
- After deleting and recreating the network stack every physical ID changed while the export names stayed the same, which is the reason the app stack will import instead of hardcoding IDs ([recreatability_test.md](../../recreatability_test.md)).
- Before the teardown, `list-imports` confirmed that no stack imported `capstone-VpcId`, so the delete was not blocked. Once the M2 app stack imports the exports, the delete order app → network becomes mandatory.
- `capstone-iam-readonly` failed and rolled back on its own without affecting `capstone-network` ([role_policy_creation.md](../../role_policy_creation.md)).

