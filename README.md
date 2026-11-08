# cloud-architecture

Capstone project for the Cloud Architectures course 2026/27: a light, DynamoDB-like key-value store, built over five milestones. All AWS work runs in the AWS Academy Learner Lab, region `us-east-1`.

| Milestone | Topic | Folder | Status |
|---|---|---|---|
| M1 | Infrastructure setup | [`capstone-m1/`](capstone-m1/) | done |
| M2 | Sharding the load | — | not started |
| M3 | Replication | — | not started |
| M4 | Monitoring and failures | — | not started |
| M5 | Preparing for production | — | not started |

## Milestone 1: infrastructure setup

### What is in the folder

| Path | Contents |
|---|---|
| `openspec/changes/setup-m1-infrastructure/` | OpenSpec change proposal, design, tasks and specs, written before the templates |
| `docs/adr/` | ADR 0001 (IaC tool: CloudFormation), 0002 (stack layout), 0003 (CIDR scheme) |
| `iac/network.yaml` | Network stack `capstone-network`: VPC `10.20.0.0/16`, two public and two private subnets in two AZs, Internet Gateway, route tables, S3 gateway endpoint, seven exports |
| `iac/iam-readonly.yaml` | View-only IAM policy and an assumable role; cannot be deployed in the Learner Lab because `iam:CreateRole` is refused |
| `iac/viewer-policy.json` | The same policy document as plain JSON, for the policy simulator |
| `role_dissection.md` | What `voclabs` and `LabRole` allow and deny, and how this was found out |
| `role_policy_creation.md` | The read-only policy and role: validation, simulation, the refused deployment |
| `vpc_creation.md` | Network deployment and verification, including a reachability test |
| `change_sets_and_drift.md` | Change sets and drift detection on the network stack |
| `quotas_and_budget.md` | Service quotas and Learner Lab limits for M2, M2 monthly budget against the $50 lab credit |
| `recreatability_test.md` | Tearing the network stack down and rebuilding it from the template |
| `ai_critique.md` | AI review of the architecture and my responses |
| `command_outputs/`, `images/` | Raw CLI sessions and console screenshots behind every document |

### How to bring it up

Requirements: an active Learner Lab session (Start Lab, green dot) and AWS CloudShell in `us-east-1`. CloudShell uses the console session (`voclabs`), so no credentials have to be copied. The AWS CLI and `cfn-lint` are preinstalled there.

1. In CloudShell, Actions → Upload file, and upload `capstone-m1/iac/network.yaml`, `iam-readonly.yaml` and `viewer-policy.json`. Then:

   ```bash
   mkdir -p ~/m1/iac && mv ~/network.yaml ~/iam-readonly.yaml ~/viewer-policy.json ~/m1/iac/
   cd ~/m1
   aws sts get-caller-identity          # must show assumed-role/voclabs/...
   ```

2. Validate and deploy the network stack:

   ```bash
   aws cloudformation validate-template --template-body file://iac/network.yaml
   cfn-lint iac/network.yaml
   aws cloudformation deploy --stack-name capstone-network --template-file iac/network.yaml
   ```

   Creation takes about a minute and ends with `Successfully created/updated stack - capstone-network`.

3. Optionally, try the IAM stack. It is expected to fail on `iam:CreateRole` and roll back; the failure is the evidence (see `role_policy_creation.md`):

   ```bash
   ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
   aws cloudformation create-stack --stack-name capstone-iam-readonly \
     --template-body file://iac/iam-readonly.yaml \
     --parameters ParameterKey=TrustedPrincipalArn,ParameterValue=arn:aws:iam::${ACCOUNT_ID}:root \
     --capabilities CAPABILITY_NAMED_IAM
   aws cloudformation wait stack-create-complete --stack-name capstone-iam-readonly   # fails: ROLLBACK_COMPLETE
   aws cloudformation delete-stack --stack-name capstone-iam-readonly
   ```

### How to verify it

```bash
VPC_ID=$(aws cloudformation list-exports --query "Exports[?Name=='capstone-VpcId'].Value" --output text)

# seven exports with the capstone- prefix
aws cloudformation list-exports --query "Exports[].[Name,Value]" --output table

# four subnets in two AZs; public ones assign public IPv4
aws ec2 describe-subnets --filters Name=vpc-id,Values=$VPC_ID \
  --query "sort_by(Subnets,&CidrBlock)[].[Tags[?Key=='Name']|[0].Value,CidrBlock,AvailabilityZone,MapPublicIpOnLaunch]" --output table

# public route table: local + 0.0.0.0/0 -> igw; private: local + S3 prefix list -> vpce, no default route
for RT in capstone-rt-public capstone-rt-private; do echo "== $RT"
  aws ec2 describe-route-tables --filters Name=vpc-id,Values=$VPC_ID Name=tag:Name,Values=$RT \
    --query "RouteTables[0].Routes[].[DestinationCidrBlock||DestinationPrefixListId,GatewayId]" --output table; done

# the stack matches its template
aws cloudformation detect-stack-drift --stack-name capstone-network
```

Expected results and a reachability test with two instances are in `vpc_creation.md`. In the console, VPC → Your VPCs → `capstone-vpc` → Resource map shows the whole topology.

### How to tear it down

```bash
aws cloudformation delete-stack --stack-name capstone-network
aws cloudformation wait stack-delete-complete --stack-name capstone-network
```

From M2 on, delete the application stack first: CloudFormation refuses to delete the network stack while another stack imports its exports.

The network stack has no hourly cost (VPC, subnets, route tables, Internet Gateway and the S3 gateway endpoint are free), so it can stay deployed between sessions.

### What changed since the previous milestone

This is the first milestone; everything in `capstone-m1/` is new. Results in short:

- Session role `voclabs` can create VPCs, launch small instances and create IAM policies, but cannot create IAM roles, use large instance types, use regions other than `us-east-1` and `us-west-2`, or read the lab's own policies.
- The network stack deploys in about a minute and was rebuilt from the template alone in 31 s of teardown and 31 s of creation, with nothing broken on the first attempt.
- No AWS quota limits M2; the Learner Lab limits (at most 9 running instances, 32 vCPUs) and the $50 budget do. M2 costs about $25 a month running 24/7 without a NAT gateway and about $58 with one.

Open items carried into M2 (from the ADRs and the AI review): a third subnet pair for the third AZ, the egress decision for the private subnets, and how the CI/CD pipeline gets credentials in the lab.
