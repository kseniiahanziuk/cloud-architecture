# AI design review — Milestone 1

The defense requires an AI critique of the architecture and an argued accept/refute for 2–3 of its points. The section "Review (model output)" below is the model's answer, copied unedited; the prompt is given above it.

## How the review was produced

- Model and interface: Claude Opus 5.5, claude.ai, with read access to the project folder (not a fresh chat limited to the files below)
- Date: 2026-11-02
- Material given to the model: `iac/network.yaml`, `iac/iam-readonly.yaml`, ADR 0001–0003, `openspec/changes/setup-m1-infrastructure/proposal.md`. The model also read `iac/viewer-policy.json`, `design.md`, `role_dissection.md`, `vpc_creation.md`, `change_sets_and_drift.md` and `quotas_and_budget.md` to check claims against evidence.

Prompt used:

```
You are reviewing the infrastructure for Milestone 1 of a university capstone: a light,
DynamoDB-like key-value store that will later get a coordinator, consistent-hash sharding
(M2), 3+ replicas per shard (M3), monitoring (M4) and autoscaling (M5).
Environment: AWS Academy Learner Lab, us-east-1, fixed credit budget, no IAM role creation.

Review the attached CloudFormation templates and ADRs as a critical senior cloud architect.
List concrete weaknesses, each with: severity (high/medium/low), what is wrong, why it matters
for later milestones or for the budget, and what you would change. Do not praise.
Point to the file and resource for each issue.
```

## Review (model output)

Scope: `iac/network.yaml`, `iac/iam-readonly.yaml`, `iac/viewer-policy.json`, ADR 0001–0003. To check claims against evidence I also read `proposal.md`, `design.md`, `role_dissection.md`, `vpc_creation.md`, `change_sets_and_drift.md` and `quotas_and_budget.md`. Issues are ordered by severity. Prices are us-east-1 On-Demand list prices; the two I looked up are cited at the end, the others are marked "verify".

### R1. The private tier can reach S3 and nothing else (high)

Where: `iac/network.yaml` → `PrivateRouteTable`, `S3GatewayEndpoint`; ADR 0003 ("No NAT gateway … Revisited in Milestone 2"); `proposal.md`, Out of scope.

What is wrong: the private subnets have a route to the S3 prefix list and nothing else. Your own reachability test in `vpc_creation.md` already shows the effect: the private instance never registered with Systems Manager. The same applies to CloudWatch (`monitoring`, `logs`), EC2 API calls from the instance, ECR if you ship containers, and any non-AWS host (PyPI, GitHub).

Why it matters: in M2 you have no way to open a shell on a shard node (no Session Manager, no bastion defined anywhere). In M4 the CloudWatch agent and any `PutMetricData` from the nodes cannot leave the subnet; only the hypervisor-level EC2 metrics will exist. The budget document treats "S3 endpoint, no NAT" as the $0 option, but the alternative to NAT for these APIs is interface endpoints, billed at $0.01 per hour per endpoint per AZ and not stopped by the lab. Session Manager alone needs three (`ssm`, `ssmmessages`, `ec2messages`); in two AZs that is 6 × 730 h × $0.01 = $43.80 a month, more than the NAT gateway you rejected. Adding `monitoring` and `logs` raises it further. So the egress decision is not an M2 detail; it sets the cost floor of M4.

One correction in your favour: `quotas_and_budget.md` says "the AMI must contain everything else the nodes need". Amazon Linux 2023 repositories are hosted in S3 and AWS documents installing packages through an S3 gateway endpoint, so `dnf` should work from the private subnets today. Only third-party sources (PyPI, GitHub releases) are actually blocked. Worth a one-line test on the next private instance.

What I would change: write the egress ADR now. Options worth costing: (a) a NAT instance (`t3.nano`, about $0.0052/h, verify) in a public subnet with `SourceDestCheck: false`, added to `network.yaml` behind a `Condition` so it can be switched off; the lab stops it with the other instances, so it costs roughly as much as one more node; (b) shard nodes in public subnets with public IPv4 and security groups allowing no inbound from outside the VPC ($0.005/h per address while running); (c) interface endpoints only in a short-lived stack created at session start and deleted at the end. Whatever you choose, give the S3 gateway endpoint a policy limited to your artifact bucket and the AL2023 repository bucket instead of the default full access.

### R2. Two AZs cannot survive the loss of the AZ that holds the majority (high, M3)

Where: ADR 0003, Consequences ("Two AZs, not three: enough to test AZ failure for 3 replicas (2 + 1 placement)"); `network.yaml` → the four subnets.

What is wrong: with three replicas spread 2 + 1, losing the AZ that holds two leaves one replica. Under the usual Dynamo-style settings for N = 3 (W = 2, R = 2), every shard whose majority sat in that AZ loses write and quorum-read availability. With two AZs one of them always holds a majority of every replica set, so the system tolerates the loss of the minority AZ only. The ADR's own context says replicas "should survive the loss of one Availability Zone", and the chosen design does not meet that.

Why it matters: the M3 failure test will either be run only against the minority AZ, which proves little, or will fail. Sloppy quorum with hinted handoff could keep writes going, but that is an application design choice you have not made yet and it weakens consistency.

What I would change: add the third subnet pair now (`10.20.2.0/24`, `10.20.12.0/24`, `!Select [2, !GetAZs ""]`). Subnets cost nothing. Adding them later is not a replacement, but it does mean editing exports and the app stack's imports in the same milestone where you are building replication. Correct the ADR sentence either way.

### R3. AZ choice by list index does not control which physical zone you get (medium)

Where: `network.yaml` → `AvailabilityZone: !Select [0|1, !GetAZs ""]` on all subnets; ADR 0003 ("AZs are chosen with Fn::GetAZs and Fn::Select, not by name, because AZ names map to different physical zones").

What is wrong: `Fn::GetAZs` returns AZ names in alphabetical order, so index 0 is always `us-east-1a`, which is exactly the per-account name the ADR says it avoids. The stated reason does not support the mechanism. In us-east-1 at least one physical zone (`use1-az3`) offers a reduced set of instance types; I have not verified whether `t3.micro`/`t3.small` are among the missing ones, so treat that as a risk to check, not a fact.

Why it matters: if one of your two subnets lands in a zone without the instance type, M2 launches fail with "instance type not supported in AZ". Fixing it means changing the subnet's AZ, which replaces the subnet, which CloudFormation refuses while the app stack imports its export (you demonstrated this in `change_sets_and_drift.md`).

What I would change: run `aws ec2 describe-availability-zones --query "AvailabilityZones[].[ZoneName,ZoneId]"` and `aws ec2 describe-instance-type-offerings --location-type availability-zone --filters Name=instance-type,Values=t3.micro,t3.small`, record the result in ADR 0003, and turn the AZs into parameters of type `AWS::EC2::AvailabilityZone::Name` with defaults you have checked. Fix the ADR's reasoning: the template is portable because it hardcodes no names, and `GetAZs` does not change which physical zone index 0 points to.

### R4. The planned app stack mixes stateful shard nodes with everything that changes often (medium, M2–M5)

Where: ADR 0002, decision table (`capstone-app`: coordinator, shards, security groups); nothing in the templates or ADRs about `DeletionPolicy` / `UpdateReplacePolicy`.

What is wrong: ADR 0002 separates network from application because the application changes on most commits, then puts the stateful part of the application (shard nodes whose EBS volumes hold the data) in the same stack as the stateless coordinator, security groups and, by implication, the M4 alarms and M5 Auto Scaling resources. Changing `ImageId` or `SubnetId` on an `AWS::EC2::Instance` replaces it, and a failed update can roll back through a replacement.

Why it matters: a routine AMI bump in M3 can replace all replicas of a shard in one update. With the default `UpdateReplacePolicy: Delete`, the old root volume and the data on it are gone.

What I would change: decide in ADR 0002 (or a new ADR) where shard data lives and how replacement happens. Either keep data on separate `AWS::EC2::Volume` resources with `DeletionPolicy` and `UpdateReplacePolicy` set to `Retain` or `Snapshot`, in a stack of their own; or state that a replica's data is rebuilt from its peers and roll node replacements one at a time (Auto Scaling group with a rolling update policy). Put monitoring (M4) in its own stack so dashboard edits never touch nodes.

### R5. Exports are hardcoded and too few for per-AZ placement (medium)

Where: `network.yaml` → `Outputs` (`capstone-VpcId`, `capstone-PrivateSubnetA`, …); ADR 0002.

What is wrong: export names are literal strings, so a second copy of the network (for example a throwaway stack to test R2 or R3) cannot be deployed in the same account. The outputs also omit the AZ of each subnet, the public route table and the AZ count. The app stack cannot call `GetAtt` on an imported ID, so it has no way to know which AZ a subnet is in when it places replicas.

Why it matters: replica placement in M3 is per AZ; without the AZ exported you will hardcode it in the app stack, which reintroduces the problem R3 is about.

What I would change: export `!GetAtt PrivateSubnetA.AvailabilityZone` (and the same for the other subnets), prefix export names with `!Sub "${AWS::StackName}-…"`, and pass the stack name to the app stack as a parameter. If export lock-in becomes a problem when subnets must be replaced, SSM Parameter Store parameters are an alternative that does not block replacement (whether `voclabs` may write parameters is untested; check before relying on it).

### R6. ADR 0001 does not resolve how CI/CD gets credentials (medium, M2)

Where: ADR 0001, Context ("A pipeline will need them refreshed by hand") and Consequences; `quotas_and_budget.md` says the pipeline runs on GitHub Actions.

What is wrong: the standard way for GitHub Actions to deploy to AWS is OIDC federation, which needs an IAM OIDC provider and a role. You cannot create roles (`role_dissection.md`), so that path is closed. The only remaining option is pasting the session's temporary `voclabs` keys into GitHub secrets. The ADR names the problem and moves on.

Why it matters: those keys carry everything `voclabs` can do in the account, they expire with the session, and between sessions every pipeline run will fail. If M2 is graded on a working pipeline, this is the first thing that breaks.

What I would change: add a consequence to ADR 0001 (or an M2 ADR) stating that deployment runs only during a lab session, that credentials are stored as an environment secret with manual approval, and that the pipeline's AWS step is a thin wrapper around a script you can also run from CloudShell. Then the pipeline failing between sessions is documented behaviour, not a defect.

### R7. The budget only counts resources the lab stops (medium, budget)

Where: `quotas_and_budget.md`, sections 3.3–3.4; no ADR covers cost rules.

What is wrong: the lab-hours scenario relies on the lab stopping instances. Several resources likely in M3–M5 are billed by the hour and are not instances: interface endpoints (R1), a load balancer if the M5 Auto Scaling group sits behind one (Application Load Balancer about $0.0225/h, roughly $16/month, verify), Elastic IPs, CloudWatch custom metrics and alarms in M4 (per metric and per alarm per month, verify current prices), and EBS volumes, which you did account for. The $50 has to cover M2–M5.

Why it matters: one forgotten load balancer or endpoint set consumes a third to most of the budget over a month, and the lab's cost display lags by hours.

What I would change: add a rule to an ADR: no resource billed per hour independently of instances is created without a matching teardown step in the same session's script. Extend the budget table with a "fixed monthly cost" column for each milestone as it is designed.

### R8. The Deny in the viewer policy does not deliver what its comment promises (medium)

Where: `iam-readonly.yaml` → `ViewerPolicy`, statements `AllowViewMetadata` and `DenyDataReads` (and the same content in `viewer-policy.json`).

What is wrong: the comment says stored data "stays unreadable even if the role is given broader policies". The Deny list misses several read paths, for example `dynamodb:PartiQLSelect`, `dynamodb:GetRecords` (Streams), `dynamodb:ExportTableToPointInTime`, `logs:StartQuery`/`logs:GetQueryResults`, `logs:StartLiveTail` and `kms:Decrypt`. The Allow side leaks too: `ec2:Describe*` includes `DescribeInstanceAttribute` and `DescribeLaunchTemplateVersions`, both of which return instance user data, the place where bootstrap secrets usually end up. Finally, your key-value store keeps its data on EBS behind its own API, not in DynamoDB or S3, so the Deny protects services the project does not use as a data store.

Why it matters: at the defense the comment is a factual claim that can be checked and refuted with one action name.

What I would change: either soften the comment to "denies the common data-read actions of S3, DynamoDB, Secrets Manager, SSM and CloudWatch Logs" or rewrite the Deny as an explicit list maintained against the service authorization reference. Add a design rule that no secrets go into user data. If you want the viewer to be unable to read shard data, the control is network-level (security groups) and application-level, and the ADR should say so.

### R9. The MFA condition may make the role unassumable by anyone in this account (low)

Where: `iam-readonly.yaml` → `ViewerRole.AssumeRolePolicyDocument`, `Condition: Bool: aws:MultiFactorAuthPresent: "true"`.

What is wrong: everyone in this account works through a federated `voclabs` session. Whether such a session carries `aws:MultiFactorAuthPresent = true` is not shown anywhere in your evidence. If the key is absent, the `Bool` test does not match and the assume call is refused, so the role would never be usable even in an account that allowed creating it. Trusting `arn:aws:iam::<account>:root` also delegates the decision to every identity policy in the account, which the template description does not mention.

What I would change: verify with `simulate-principal-policy` using `--context-entries` for the MFA key, or state in the spec that the condition assumes IAM users with MFA. Add an `AllowedPattern` to `TrustedPrincipalArn`.

### R10. The IAM template's description contradicts your own findings (low)

Where: `iam-readonly.yaml` → `Description` ("IAM writes refused"); ADR 0001 Context; ADR 0002 Context ("cannot be deployed in the Learner Lab at all").

What is wrong: `role_dissection.md` shows `iam:CreatePolicy` succeeds and only `iam:CreateRole` fails. The template and ADRs still state the original expectation. `RoleName` and `ManagedPolicyName` are hardcoded, which also forces `CAPABILITY_NAMED_IAM` and prevents a second copy.

What I would change: update the three texts to "policy creation allowed, role creation refused". Consider splitting the template so the policy deploys as evidence that it is valid and only the role stack fails.

### R11. The policy exists in two copies (low)

Where: `iac/viewer-policy.json` and `iam-readonly.yaml` → `ViewerPolicy.PolicyDocument`.

What is wrong: the JSON file was used for the `create-policy` probe; the template carries the same statements inline. Nothing keeps them equal.

What I would change: keep one source. A short script that loads the YAML, extracts the document and diffs it with the JSON (or generates the JSON) is enough.

### R12. Public subnets auto-assign billed IPv4 addresses (low)

Where: `network.yaml` → `PublicSubnetA`, `PublicSubnetB`, `MapPublicIpOnLaunch: true`.

What is wrong: any instance launched there gets a public IPv4 address at $0.005/h, including ones that do not need it.

What I would change: set it to `false` and request a public address explicitly in the launch template of the instances that need one (YCSB client, NAT instance).

### R13. Tags are inconsistent and not usable for cost tracking (low)

Where: `network.yaml` → only `Vpc` has `project: capstone`; `InternetGateway`, both route tables and `S3GatewayEndpoint` have no `project` tag; `milestone: m1` is on `PublicSubnetA` only, left over from the change-set experiment.

What I would change: remove resource-level `project`/`milestone` tags and pass them as stack tags (`--tags project=capstone milestone=m1`), which CloudFormation propagates to supported resources. Whether you can activate cost allocation tags in the lab is untested.

### R14. CIDRs are parameters without a use case or validation (low)

Where: `network.yaml` → `Parameters`; ADR 0003, "CIDRs are template parameters with these defaults".

What is wrong: no parameter has an `AllowedPattern`, and any non-default value replaces subnets (your change-set experiment). Nothing enforces the reserved `10.20.20.0/22` range either; it exists only in the ADR.

What I would change: either make them constants or add `AllowedPattern` and a note in the template pointing to ADR 0003's table.

### R15. No VPC flow logs (low, M4)

Where: `network.yaml`.

Why it matters: when replication traffic between AZs misbehaves in M3–M4, flow logs are the only record of rejected connections at the security group level.

What I would change: add an `AWS::EC2::FlowLog` to an S3 bucket behind a `Condition`, enabled only while debugging. The CloudWatch Logs destination needs a delivery role; check whether `LabRole` can serve. The S3 destination does not need one.

### R16. ADR status and open TODOs (low)

Where: ADR 0001–0003, `Status: Proposed` and "To verify in the lab" sections.

What is wrong: all three decisions are implemented and deployed, and several TODO(verify) items are already answered in your other documents (exports exist per `vpc_creation.md`, two AZs returned, CloudFormation works for non-IAM resources). At a defense, "Proposed" with stale TODOs reads as unfinished.

What I would change: set status to Accepted, replace each TODO with the observed result and a link to the evidence.

### Sources

- AWS PrivateLink pricing (interface endpoint hourly charge per AZ): https://aws.amazon.com/privatelink/pricing/ and https://docs.aws.eu/vpc/latest/privatelink/privatelink-access-aws-services.html
- Installing Amazon Linux packages through an S3 gateway endpoint: https://aws.amazon.com/premiumsupport/knowledge-center/ec2-al1-al2-update-yum-without-internet

## Points and my response

For each point: the model's claim in my own words, my decision with the argument, and what changed. Responses written on 2026-11-07.

### 1. R2: two AZs cannot survive the loss of the AZ that holds the majority (high)

Claim: with three replicas per shard spread over two AZs, one AZ always holds two of them. If that AZ fails, one replica is left, so a quorum of W = 2 or R = 2 cannot be reached and the shard stops accepting writes and quorum reads. ADR 0003 claimed the opposite ("enough to test AZ failure for 3 replicas").

Decision: Accept.

Argument: the arithmetic is correct. With N = 3 and two AZs the placement is always 2 + 1, so the design survives only the loss of the minority AZ, while ADR 0003's own context says replicas should survive the loss of one AZ. Leaving it would make the M3 failure test either meaningless (only the minority AZ is failed) or a failure. A third subnet pair costs nothing, and adding subnets does not replace existing ones. Doing it later is more expensive than it looks: once the M2 app stack imports the network exports, changes to the network stack are constrained by those imports, as I saw in the change-set experiment in [change_sets_and_drift.md](change_sets_and_drift.md).

Change: ADR 0003 now states the limitation and the follow-up decision: a third pair, `10.20.2.0/24` (public) and `10.20.12.0/24` (private) in `!Select [2, !GetAZs ""]`, is added to `iac/network.yaml` at the start of M2, before any stack imports the exports, after checking that this account has a third AZ offering the planned instance types. The template itself is unchanged in M1, so it still matches the deployed stack and the evidence.

### 2. R8: the explicit Deny promises more than it delivers (medium)

Claim: the comment above `DenyDataReads` says stored data "stays unreadable even if the role is given broader policies", but the Deny list misses other ways to read data (for example `dynamodb:PartiQLSelect`, `logs:StartQuery`, `kms:Decrypt`), `ec2:Describe*` includes actions that return instance user data, and the project's own data lives on EBS behind its own API, which this policy does not cover at all.

Decision: Accept in part.

Argument: I accept that the comment overstates. It is a claim about every possible read path, and one missing action name refutes it. I do not accept that the design is wrong. An allow-list for what the viewer should do, plus an explicit Deny for the common data reads as a guardrail that survives an extra policy being attached, is the correct use of the two effects, and the simulator confirmed it behaves as intended (`role_policy_creation.md`: Describe allowed, RunInstances implicit deny, GetObject and Scan explicit deny). Protecting the key-value store's own data is not an IAM-policy question: it is decided by security groups and by the store's API authorisation, which belong to M2 and M4.

Change: the comment in `iac/iam-readonly.yaml` now says the Deny covers the common data-read actions of S3, DynamoDB, Secrets Manager, SSM Parameter Store and CloudWatch Logs, and that it is not a complete list. A design rule for the coming milestones: no secrets in EC2 user data, since `ec2:Describe*` can return it.

### 3. R12: public subnets should not assign public IPv4 addresses automatically (low)

Claim: `MapPublicIpOnLaunch: true` on both public subnets gives every instance launched there a billed public IPv4 address; it should be off, with addresses requested explicitly in the launch templates of instances that need one.

Decision: Refute.

Argument: a public subnet in this design exists only for instances that must reach the internet without NAT or be reached from it: the YCSB client now, and possibly a load balancer or NAT instance later. The coordinator and shards go into the private subnets, where no address is assigned. For an instance in a public subnet, a public address is the normal case, and an instance there without one has neither internet access nor Session Manager, which fails silently. The cost the review worries about is $0.005 per hour only while such an instance runs, about $0.05 a month for the planned 10 benchmark hours. Turning the setting off would move the same decision into every launch template without saving anything measurable. I would reconsider only if something that needs no public address had to run in a public subnet.

Change: none.

## Points not taken up

- R1 (private tier reaches only S3): the facts are right, and the correction about Amazon Linux repositories being reachable through the S3 gateway endpoint is useful. Egress is out of scope in the M1 proposal because it depends on the M2 compute model; R1 is an input to the M2 egress ADR, which has to compare NAT gateway, NAT instance, interface endpoints and public subnets with tight security groups.
- R3 (AZ choice by index): accepted as far as the reasoning goes. ADR 0003 now says that `Fn::GetAZs` only keeps AZ names out of the template and does not choose the physical zone. Turning AZs into parameters is left for the third subnet pair in M2.
- R4 (stateful shards in the app stack): an M2–M3 design decision; the stack layout for stateful nodes, `DeletionPolicy` and rolling replacement go into the M2 and M3 ADRs.
- R5 (hardcoded export names, no AZ exports): fine for one copy of the network in M1; exporting each subnet's AZ is planned together with the third subnet pair, since M3 replica placement needs it.
- R6 (CI/CD credentials): correct that OIDC is impossible without creating a role. Deployment with session credentials only during a lab session will be documented in the M2 pipeline ADR.
- R7 (costs the lab does not stop): agreed; the budget will get a fixed-monthly-cost column per milestone as each one is designed. M1 creates no such resources.
- R9 (MFA condition may make the role unusable): not verified; the condition targets IAM users who sign in with MFA. It can be tested with `simulate-principal-policy --context-entries` if roles ever become creatable.
- R10 (template description says "IAM writes refused"): correct. The actual result, `iam:CreatePolicy` allowed and only `iam:CreateRole` refused, is recorded in `role_dissection.md` and `role_policy_creation.md`; the proposal keeps the expectation as it was written before implementation.
- R11 (policy in two copies): low risk in M1 because both copies were checked by the same tools; a generated JSON file is a cleanup for later.
- R13 (inconsistent tags): the `milestone` tag on one subnet is left over from the change-set experiment on purpose; moving project tags to stack level is a cleanup for M2.
- R14 (CIDR parameters without validation): low; `AllowedPattern` can be added together with the third subnet pair.
- R15 (no flow logs): useful for M3–M4 debugging; to be considered in the M4 monitoring ADR.
- R16 (ADR status and TODOs): done. All three ADRs are Accepted and their "To verify" sections are replaced by observed results with links.
