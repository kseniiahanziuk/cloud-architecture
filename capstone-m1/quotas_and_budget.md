# Milestone 2: service quotas and budget

Milestone 1 asks for two planning inputs for Milestone 2: the service quotas that could limit it, and its monthly cost with two shards compared with my lab budget. M2 is not designed yet, so both rest on the topology assumed in section 1. If the M2 design differs, this document is updated then.

All commands ran in CloudShell; the full session is in [`quotas-session.txt`](command_outputs/quotas_and_budget/quotas-session.txt).

## 1. What M2 is assumed to run

One coordinator and two shard nodes, each a `t3.micro` (2 vCPU, 1 GiB) with an 8 GiB gp3 root volume, running 24/7 in the private subnets. One YCSB client, a `t3.small` (2 vCPU, 2 GiB), in a public subnet with a public IPv4 address, started only for benchmark runs (about 10 hours a month). The S3 gateway endpoint from M1 lets the private instances download build artifacts from S3. The CI/CD pipeline runs on GitHub Actions, outside AWS.

Private subnets have no route to the internet (ADR 0003), so the private instances cannot install packages from public repositories. There are three ways to deal with that, and the choice affects the budget more than anything else:

| Option | Monthly cost (730 h) | Consequence |
|---|---|---|
| NAT gateway | $32.85 + $0.045 per GB processed | private instances reach the internet; billed every hour it exists |
| Build artifacts uploaded to S3 by the pipeline, downloaded through the S3 gateway endpoint | $0 | already in place; the AMI must contain everything else the nodes need |
| Shards in public subnets with public IPv4 | +$0.005 per hour per address | defeats the purpose of the private subnets |

My working assumption for M2 is the S3 endpoint without NAT. The decision will get its own ADR in M2.

## 2. Service quotas that can limit M2

Two layers of limits apply. AWS Service Quotas exist in every account. The Learner Lab adds its own restrictions on top, which I cannot raise: a normal account can request higher quotas, but the lab offers no way to submit such a request, so every value below is a hard ceiling for this project.

### 2.1 Learner Lab restrictions

These limits are set by the Learner Lab, not by AWS Service Quotas, so they do not appear in the Service Quotas console, and a quota request cannot raise them. They come from the Learner Lab README ("Service usage and other restrictions"), from the lab page, and from my own tests in [role_dissection.md](role_dissection.md).

| Limit | Value | Source | M2 uses | Can it limit M2? |
|---|---|---|---|---|
| Regions | `us-east-1` and `us-west-2` only | README; tested: `us-west-2` read worked, `us-west-1` refused | `us-east-1` | No |
| EC2 instance sizes | nano, micro, small, medium, large | README; tested: `t3.micro` dry run allowed, `m5.4xlarge` refused | micro, small | No |
| Purchase option | On-Demand only | README | On-Demand | No, but Spot and Savings Plans are not available |
| Concurrently running EC2 instances | at most 9, counted across all services that launch instances | README | 4 | No for M2; M3 needs about 8 (see 2.3) |
| vCPUs of running instances | at most 32 | README | 8 | No |
| 20 or more running instances | the account is deactivated and its resources deleted | README | — | Must never happen; relevant for M5 autoscaling |
| EBS volume size | at most 100 GB | README | 8 GiB | No |
| EBS volume types | gp2, gp3, sc1, standard; no Provisioned IOPS | README | gp3 | No |
| IAM roles | cannot be created; use `LabRole` / `LabInstanceProfile` | README; tested: `iam:CreateRole` refused | `LabInstanceProfile` | Yes: every instance must use `LabInstanceProfile` |
| Session length | 4 hours; pressing Start Lab again resets the timer | README, lab page | — | No |
| End of session | EC2 instances are stopped; other resources, such as load balancers and NAT gateways, keep running and keep being billed | README | EC2 only | No for M2, but anything not stopped is billed between sessions (section 3.3) |
| Budget | $50 for the whole lab; the figure on the lab page is updated with a delay of several hours | lab page, README | see section 3 | Yes: the main limit |

![](images/quotas_and_budget/learner-lab-budget.png)

When I took the screenshot, $0 of the $50 had been used. The budget has to cover M2 through M5, not only M2, and because the figure lags, it cannot show the cost of something just created.

`LabInstanceProfile` is enough for M2: `LabRole` trusts EC2 and allows S3 reads and writes ([role_dissection.md](role_dissection.md)).

### 2.2 AWS Service Quotas

I queried each service twice: `list-service-quotas` returns the value applied to my account, and `list-aws-default-service-quotas` returns AWS's default for a new account. Where the two differ, the lab has changed the quota.

```bash
aws service-quotas list-service-quotas --service-code ec2 \
  --query "Quotas[?contains(QuotaName,'On-Demand Standard') || contains(QuotaName,'Elastic IP')].[QuotaName,QuotaCode,Value]" --output table
aws service-quotas list-aws-default-service-quotas --service-code ec2 \
  --query "Quotas[?contains(QuotaName,'On-Demand Standard') || contains(QuotaName,'Elastic IP')].[QuotaName,QuotaCode,Value,Adjustable]" --output table
# same pair for vpc, ebs, cloudformation; s3 with the default command only
```

| Quota | Code | Applied | Default | M2 needs | Can limit M2? |
|---|---|---|---|---|---|
| Running On-Demand Standard (A, C, D, H, I, M, R, T, Z) instances, vCPUs | `L-1216C47A` | 256 | 5 | 8 | No |
| EC2-VPC Elastic IPs | `L-0263D0A3` | 5 | 5 | 0 | No |
| VPCs per Region | `L-F678F1CE` | 5 | 5 | 2 (default VPC + `capstone-vpc`) | No |
| Subnets per VPC | `L-407747CB` | 200 | 200 | 4 | No |
| Internet gateways per Region | `L-A4707A72` | 5 | 5 | 2 | No |
| Gateway VPC endpoints per Region | `L-1B52E74A` | 20 | 20 | 1 | No |
| Inbound or outbound rules per security group | `L-0EA8095F` | 60 | 60 | a few | No |
| Security groups per network interface | `L-2AFB9258` | not queried | 5 | 1–2 | No |
| Storage for gp3 volumes, TiB | `L-7A658B76` | 50 | 50 | 0.03 (4 × 8 GiB) | No |
| CloudFormation stacks | `L-0485CB21` | 2000 | 2000 | 2 | No |
| CloudFormation template outputs | `L-87D14FB7` | not queried | 200 | 7 | No |
| S3 general purpose buckets | `L-DC2B2D3D` | not queried | 10000 | 1 | No |

The vCPU quota is the only one the lab has changed, and the change matters. AWS's default for a new account is 5 vCPUs, which would not even fit M2: four instances with 2 vCPUs each need 8. The lab raised it to 256 for my account. All other applied values equal the defaults.

None of these quotas limits M2. The one to keep in mind is the vCPU count in later milestones: M3 adds replicas (two shards × three replicas, plus the coordinator and the YCSB client, is 8 instances or 16 vCPUs), and M5 adds autoscaling. Both stay far below 256, but the Learner Lab limits in 2.1 are much stricter and are reached first: at most 9 running instances and 32 vCPUs. M3 at 8 instances leaves room for one more instance, so a third shard with its three replicas would not fit. In M5 the Auto Scaling group's maximum size has to keep the total under 9 instances, and well away from 20, where the lab deactivates the account.

Two smaller observations from the outputs. CloudFormation has API rate limits that cannot be raised (`Adjustable: False`), for example `DetectStackDrift` and `CreateStack` at 2 requests per second; a CI/CD pipeline that polls stack status in a tight loop could hit them. And Service Quotas itself is rate-limited: my first `list-aws-default-service-quotas` call failed with `TooManyRequestsException` and succeeded on retry.

## 3. Monthly budget for M2

### 3.1 Prices

On-Demand list prices in `us-east-1` for Linux: `t3.micro` $0.0104 per hour, `t3.small` $0.0208 per hour, EBS gp3 $0.08 per GB-month (billed as long as the volume exists, including while the instance is stopped), a public IPv4 address $0.005 per hour, a NAT gateway $0.045 per hour plus $0.045 per GB processed. The S3 gateway endpoint is free.

### 3.2 Running 24/7, as the task asks

| Item | Calculation | Monthly |
|---|---|---|
| 3 × `t3.micro` | 3 × 730 h × $0.0104 | $22.78 |
| 3 × 8 GiB gp3 | 24 GB × $0.08 | $1.92 |
| YCSB client `t3.small` | 10 h × $0.0208 | $0.21 |
| YCSB public IPv4 | 10 h × $0.005 | $0.05 |
| Total without NAT | | $24.95 |
| NAT gateway | 730 h × $0.045 + 5 GB × $0.045 | $33.08 |
| Total with NAT | | $58.03 |

### 3.3 Running only during lab sessions

In practice the instances run only while I work. The lab stops EC2 instances when a session ends, so I assume about 80 hours a month (4 hours × 20 sessions). EBS volumes are still billed for the whole month, and a NAT gateway is not stopped by the lab, so it would still run 730 hours.

| Item | Calculation | Monthly |
|---|---|---|
| 3 × `t3.micro` | 3 × 80 h × $0.0104 | $2.50 |
| 3 × 8 GiB gp3 | 24 GB × $0.08 | $1.92 |
| YCSB client and its IPv4 | as above | $0.26 |
| Total without NAT | | $4.67 |
| NAT gateway, left in place | 730 h | +$33.08 |
| Total with NAT | | $37.75 |

### 3.4 Against the $50 lab budget

| Scenario | Monthly | Months the budget covers |
|---|---|---|
| 24/7, no NAT | $24.95 | 2.0 |
| 24/7, with NAT | $58.03 | 0.9 |
| Lab hours, no NAT | $4.67 | 10.7 |
| Lab hours, with NAT | $37.75 | 1.3 |

Without a NAT gateway, M2 fits comfortably even if everything ran around the clock, and in normal lab use it costs under $5 a month. With a NAT gateway, running 24/7 would exhaust the whole budget in under a month, and even with lab-hours use the NAT gateway alone costs about seven times as much as all the compute and storage together, because the lab does not stop it between sessions. Since the same $50 also has to cover M3 (more nodes) to M5 (autoscaling), the NAT gateway is the one cost to avoid, which supports the S3-endpoint approach from section 1.

### 3.5 Cross-check with the AWS Pricing Calculator

I rebuilt the estimate in the AWS Pricing Calculator (US East, N. Virginia) with the same inputs: Amazon EC2 with 3 × `t3.micro`, On-Demand, 730 hours a month and 8 GB gp3 each; Amazon EC2 with 1 × `t3.small`, On-Demand, 10 hours a month and no EBS volume; one in-use public IPv4 address; and, as a separate line, one NAT gateway for 730 hours with 5 GB processed. The PDF exports are in [`command_outputs/quotas_and_budget/`](command_outputs/quotas_and_budget/).

My first attempt in the calculator was wrong in three places: it kept the default instance type `t4g.nano`, priced the YCSB client as a 3-year Savings Plan running all month, and billed the IPv4 address for a full month. The first two were input mistakes and are corrected in the exported estimate.

The third is a real difference between the calculator and the table in 3.2. The calculator's public IPv4 form takes a number of addresses, not hours, so it bills the address for the whole month: 730 h × $0.005 = $3.65 instead of 10 h × $0.005 = $0.05. Its totals are therefore about $3.60 higher than mine: $28.56 without NAT and $61.64 with NAT, instead of $24.95 and $58.03 (the calculator rounds each line to cents, so the last digit can differ by one). The difference does not change the conclusion. My table keeps the 10-hour figure because the address belongs to the YCSB client and is released when that instance stops, so it is billed only while the client runs.
