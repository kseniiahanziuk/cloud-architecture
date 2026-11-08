# Design

## Context

See `proposal.md` (Why). The decisions that shape templates are recorded as ADRs; this document covers how the milestone's evidence is produced.

## Goals / Non-Goals

**Goals**

- A network stack that deploys into an empty account from `iac/network.yaml` alone, with no hardcoded IDs or AZ names.
- IAM templates that pass static validation and fail to deploy for a documented reason.
- Evidence for every claim: a screenshot, a saved command output, or a CloudFormation event.

**Non-Goals**

- Working around IAM restrictions (for example, reusing `LabRole` in place of the custom role).
- Choosing the Milestone 2 compute model. The budget uses an assumed topology that is stated in the budget document.

## Decisions

### How the role analysis is done

Three methods are used and cross-checked, because each sees a different layer:

1. Static: read the policies attached to `LabRole` and, if readable, to the session role (IAM console, JSON view).
2. Empirical: attempt actions and record the exact error text. The wording separates an implicit deny ("no identity-based policy allows") from an explicit deny in a service control policy or permissions boundary.
3. Simulator: IAM policy simulator against `LabRole`. If the simulator itself is refused, that is recorded as a finding.

The Learner Lab README ("Service usage and other restrictions") is cited as the documentary source for limits that are not visible from inside the account.

### How the IAM templates are validated

The templates cannot be deployed, so correctness is checked in three ways: CloudFormation template upload (syntax), `cfn-lint`, and the IAM policy editor's validation in the console. The failed stack's events are kept as evidence of the refusal.

### Change set and drift demonstration

A small template edit (an added tag) is applied through a change set, and a manual console edit is made on the VPC to produce drift. Both are captured before being reverted.

### Recreatability method

Teardown and rebuild use CloudFormation delete and create only. Durations are taken from the first and last stack event timestamps.

## Risks / Trade-offs

- The session role name, budget amount and exact restrictions are assumptions until verified in the lab. Mitigation: every such value is marked TODO(verify) and replaced with observed values before the defense.
- Private subnets have no internet egress, which may block package installs in Milestone 2. Mitigation: S3 gateway endpoint now; egress decision deferred to an ADR in Milestone 2.
- The budget is an estimate made before the Milestone 2 design exists. Mitigation: the assumed topology is stated explicitly, and both 24/7 and realistic lab-hours figures are given.
- Manually created test instances can block stack deletion. Mitigation: the verification checklist ends with terminating them.
