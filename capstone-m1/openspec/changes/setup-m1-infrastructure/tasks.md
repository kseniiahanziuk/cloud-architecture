## 1. Decisions (before any template)

- [x] 1.1 ADR 0001: choice of IaC tool
- [x] 1.2 ADR 0002: stack layout
- [x] 1.3 ADR 0003: CIDR addressing scheme

## 2. Role analysis

- [x] 2.1 Identify the session identity (account menu or `sts get-caller-identity`)
- [x] 2.2 Record `LabRole` permission policies and trust relationships
- [x] 2.3 Probe denied actions (create role, create policy, large instance type) and save the exact errors
- [x] 2.4 Run the IAM policy simulator against `LabRole`, or record that it is refused
- [x] 2.5 Write `role_dissection.md` (action, result, method)

## 3. IAM in IaC (not deployable)

- [x] 3.1 Write `iac/iam-readonly.yaml` (policy + assumable role)
- [x] 3.2 Validate: template upload, `cfn-lint`, IAM policy editor
- [x] 3.3 Attempt deployment and save the CREATE_FAILED events
- [x] 3.4 Write `role_policy_creation.md`: what the policy would do, why the sandbox refuses it

## 4. Network

- [x] 4.1 Write `iac/network.yaml` according to ADR 0002 and ADR 0003
- [x] 4.2 Deploy through a change set
- [x] 4.3 Verify route tables, subnets and resource map
- [x] 4.4 Verify public vs private reachability with two test instances, then terminate them
- [x] 4.5 Demonstrate drift detection after a manual edit, then revert

## 5. Planning for Milestone 2

- [x] 5.1 Record EC2, VPC and other relevant service quotas plus Learner Lab limits in `quotas_and_budget.md`
- [x] 5.2 Estimate the 2-shard monthly cost in the AWS Pricing Calculator (24/7 and lab hours, with and without NAT)
- [x] 5.3 Compare with the lab budget in `quotas_and_budget.md`

## 6. Recreatability

- [x] 6.1 Delete the network stack and record the duration
- [x] 6.2 Recreate it from `iac/network.yaml` and record the duration
- [x] 6.3 Record what failed on the first attempt in `recreatability_test.md`

## 7. Deliverables

- [x] 7.1 README: bring-up, verification, changes since previous milestone
- [x] 7.2 AI critique (`ai_critique.md`) with 2–3 accepted or refuted points
- [x] 7.3 Update ADR statuses from Proposed to Accepted
