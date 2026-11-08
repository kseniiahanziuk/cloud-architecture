# ADR 0003: CIDR addressing scheme

- Status: Accepted (2026-11-07, after deployment and the recreatability test)
- Date: 2026-10-31

## Context

The VPC needs public and private subnets. Milestone 3 adds three or more replicas per shard, which should survive the loss of one Availability Zone, and Milestone 5 adds nodes through autoscaling. A load balancer, if added, requires subnets in at least two AZs. The range must not overlap with the default VPC (`172.31.0.0/16`) or with anything the project might connect to later.

## Options considered

**`10.0.0.0/16`.** Common default, which makes overlap with other networks more likely if peering is ever needed.

**Smaller VPC (`/20`, 4,096 addresses).** Enough for this project, but private address space in a VPC costs nothing, and a smaller block limits later subnets.

**One public and two private subnets.** Cheaper to reason about, but anything public (bastion, load balancer, coordinator) would sit in one AZ only, and an Application Load Balancer could not be created.

**Two public and two private subnets, `/24` each, with a reserved range.** Covers AZ failure for both tiers and leaves blocks for later milestones.

## Decision

| Range | Purpose | AZ |
|---|---|---|
| `10.20.0.0/16` | VPC | — |
| `10.20.0.0/24` | public subnet A | first AZ in region |
| `10.20.1.0/24` | public subnet B | second AZ in region |
| `10.20.10.0/24` | private subnet A (coordinator, shards) | first AZ |
| `10.20.11.0/24` | private subnet B (coordinator, shards) | second AZ |
| `10.20.20.0/22` | reserved: M3 replicas, M5 scale-out | — |

Public subnets share one route table with `0.0.0.0/0` to the Internet Gateway. Private subnets share one route table with only the local route and the S3 gateway endpoint.

AZs are chosen with `Fn::GetAZs` and `Fn::Select` instead of being written into the template, so the template contains no AZ names and deploys unchanged in any region with at least two AZs. This does not control which physical zone a subnet lands in: `Fn::GetAZs` returns the account's AZ names in order, so index 0 resolves to `us-east-1a` in this account, and AZ names map to physical zones (AZ IDs such as `use1-az1`) differently in each account.

## Consequences

- Numbering by tier (`0–9` public, `10–19` private, `20+` reserved) makes security group rules and route tables readable at a glance.
- Each `/24` has 251 usable addresses; AWS reserves five per subnet (network, router, DNS, future use, broadcast).
- `10.20.0.0/16` avoids the default VPC and the frequently used `10.0.0.0/16`.
- Two AZs do not meet the goal stated in the context. A replica set of three spread over two AZs is placed 2 + 1, and losing the AZ that holds two replicas leaves one, so a quorum of W = 2 or R = 2 can no longer be reached for that shard. Only the loss of the minority AZ is survived. This was pointed out in the AI review (R2, [ai_critique.md](../../ai_critique.md)) and accepted.
- Follow-up decision: a third subnet pair, `10.20.2.0/24` (public) and `10.20.12.0/24` (private) in `!Select [2, !GetAZs ""]`, with its exports, is added at the start of Milestone 2, before any stack imports the network exports. Adding subnets does not replace existing resources and the ranges fit the numbering scheme without readdressing. Before adding it, `aws ec2 describe-availability-zones` and `describe-instance-type-offerings` must confirm that a third AZ exists for this account and offers the planned instance types.
- No NAT gateway, so private instances have no internet egress. Revisited in Milestone 2.
- CIDRs are template parameters with these defaults.

## Where it lives

- `iac/network.yaml`, `Parameters` and the four `AWS::EC2::Subnet` resources.

## Verified in the lab

- `Fn::Select [0|1, !GetAZs ""]` resolved to `us-east-1a` and `us-east-1b`; the four subnets have the CIDRs in the table above ([vpc_creation.md](../../vpc_creation.md)).
- The only other VPC in the account is the default VPC, `172.31.0.0/16`, so there is no overlap ([recreatability_test.md](../../recreatability_test.md), VPC list screenshot).
- Public subnets reach the internet and private subnets do not; the private subnets reach each other and the public tier through the `local` route ([vpc_creation.md](../../vpc_creation.md), reachability test).

