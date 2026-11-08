# VPC creation

Template: [`iac/network.yaml`](iac/network.yaml). The decisions behind it are in [ADR 0002](docs/adr/0002-stack-layout.md) (a separate network stack that exports its IDs) and [ADR 0003](docs/adr/0003-cidr-addressing.md) (the addressing scheme).

The stack `capstone-network` creates one VPC, `capstone-vpc` (`10.20.0.0/16`), with four subnets in two Availability Zones: two public (`10.20.0.0/24`, `10.20.1.0/24`) and two private (`10.20.10.0/24`, `10.20.11.0/24`). An Internet Gateway is attached to the VPC. The public subnets share a route table that sends `0.0.0.0/0` to the gateway; the private subnets share a route table without that route, plus an S3 gateway endpoint so that instances there can still reach S3. The stack exports the VPC ID, the VPC CIDR, the four subnet IDs and the private route table ID, so the M2 application stack can import them.

What makes a subnet public is not a property of the subnet itself. It is the route table: a subnet whose route table has `0.0.0.0/0 → Internet Gateway` can exchange traffic with the internet, provided its instances have a public IPv4 address, which is why the public subnets also assign one automatically at launch. The private subnets have no such route, so instances there can neither reach the internet nor be reached from it, whatever their security groups say.

All commands were run in AWS CloudShell from `~/m1`, with the template uploaded to `~/m1/iac/`. Full session: [`network-cloudshell-session.txt`](command_outputs/vpc_creation/network-cloudshell-session.txt).

## Validating the template

```bash
aws cloudformation validate-template --template-body file://iac/network.yaml
```

CloudFormation accepted the template and listed its five parameters with their defaults: `VpcCidr` `10.20.0.0/16`, `PublicSubnetACidr` `10.20.0.0/24`, `PublicSubnetBCidr` `10.20.1.0/24`, `PrivateSubnetACidr` `10.20.10.0/24` and `PrivateSubnetBCidr` `10.20.11.0/24`. Unlike the IAM template, it asked for no capabilities, because the network stack creates no IAM resources.

## Creating the stack through a change set

Instead of creating the stack directly, I created a change set first, so I could see what CloudFormation would do before anything was created:

```bash
aws cloudformation create-change-set --stack-name capstone-network --change-set-name initial \
  --change-set-type CREATE --template-body file://iac/network.yaml
aws cloudformation wait change-set-create-complete --stack-name capstone-network --change-set-name initial
aws cloudformation describe-change-set --stack-name capstone-network --change-set-name initial \
  --query "Changes[].ResourceChange.[Action,LogicalResourceId,ResourceType]" --output table
```

```
|  Add|  InternetGatewayAttachment            |  AWS::EC2::VPCGatewayAttachment         |
|  Add|  InternetGateway                      |  AWS::EC2::InternetGateway              |
|  Add|  PrivateRouteTable                    |  AWS::EC2::RouteTable                   |
|  Add|  PrivateSubnetARouteTableAssociation  |  AWS::EC2::SubnetRouteTableAssociation  |
|  Add|  PrivateSubnetA                       |  AWS::EC2::Subnet                       |
|  Add|  PrivateSubnetBRouteTableAssociation  |  AWS::EC2::SubnetRouteTableAssociation  |
|  Add|  PrivateSubnetB                       |  AWS::EC2::Subnet                       |
|  Add|  PublicDefaultRoute                   |  AWS::EC2::Route                        |
|  Add|  PublicRouteTable                     |  AWS::EC2::RouteTable                   |
|  Add|  PublicSubnetARouteTableAssociation   |  AWS::EC2::SubnetRouteTableAssociation  |
|  Add|  PublicSubnetA                        |  AWS::EC2::Subnet                       |
|  Add|  PublicSubnetBRouteTableAssociation   |  AWS::EC2::SubnetRouteTableAssociation  |
|  Add|  PublicSubnetB                        |  AWS::EC2::Subnet                       |
|  Add|  S3GatewayEndpoint                    |  AWS::EC2::VPCEndpoint                  |
|  Add|  Vpc                                  |  AWS::EC2::VPC                          |
```

All 15 resources in the template appear, each with the action `Add`, which is what a change set for a new stack should show. For a new stack this is mostly a confirmation; the change set becomes more useful for updates, where it shows which existing resources would be modified or replaced ([change_sets_and_drift.md](change_sets_and_drift.md)).

Then I executed it:

```bash
date -u          # Sat Oct 31 01:47:36 PM UTC 2026
aws cloudformation execute-change-set --stack-name capstone-network --change-set-name initial
time aws cloudformation wait stack-create-complete --stack-name capstone-network
                 # real 1m0.966s
date -u          # Sat Oct 31 01:49:42 PM UTC 2026
```

The waiter returned after about 61 seconds, so the stack took roughly a minute to create. The two `date` values are about two minutes apart because they also include the time I spent typing the commands between them.

The console's timeline view of the stack events shows the same deployment in more detail:

![](images/vpc_creation/stack-events-timeline.png)

The stack started at 15:47:01 local time (13:47:01 UTC) and the last resource, `PublicDefaultRoute`, finished at about 15:48:07, so the resources themselves took a little over a minute. The order follows the references in the template. The VPC and the Internet Gateway start first because they depend on nothing. The subnets, route tables and the gateway attachment start only once the VPC exists, since they need its ID. The route table associations and the S3 endpoint wait for the subnets and route tables, and the default route comes last because it needs both the public route table and the attached gateway (the template also has an explicit `DependsOn: InternetGatewayAttachment` for it). Independent resources are created in parallel, which is why the whole stack takes about a minute instead of the sum of all bars. The long olive bars are CloudFormation's consistency checks: for the Internet Gateway and both route tables it waited about 10 seconds after creation for the new resource to be visible everywhere before marking it complete.

All 15 resources ended in `CREATE_COMPLETE`, each with its physical ID:

![](images/vpc_creation/stack-resources.png)

The stack list in the same screenshots also shows a second stack, `c235010a5906184l18043995t1w547147991686`, created at 12:59:49 local time. I did not create it. Its name is the `cloudlab` tag value from `LabRole`, so it is the lab's own stack that set up my environment, including the `VocLabPolicy` policies ([role_dissection.md](role_dissection.md)). It must not be touched.

## Outputs and exports

```bash
aws cloudformation list-exports --query "Exports[].[Name,Value]" --output table
```

```
|  capstone-PrivateRouteTable |  rtb-08a7f5b1b82311398     |
|  capstone-PrivateSubnetA    |  subnet-0f425424b5ac1aa07  |
|  capstone-PrivateSubnetB    |  subnet-0590045aa8090293a  |
|  capstone-PublicSubnetA     |  subnet-0a69c44bfddf8ab6e  |
|  capstone-PublicSubnetB     |  subnet-02b289ee118543953  |
|  capstone-VpcCidr           |  10.20.0.0/16              |
|  capstone-VpcId             |  vpc-022e771f4fbc83e06     |
```

All seven outputs are exported under the `capstone-` names, so another stack can read them with `Fn::ImportValue`. These IDs are specific to this deployment and will change when the stack is recreated ([recreatability_test.md](recreatability_test.md)), which is why the M2 stack will import them instead of hardcoding them.

In the console the same values appear on the stack's Outputs tab and, account-wide, under CloudFormation → Exports, where each export also names the stack that owns it:

![](images/vpc_creation/stack-outputs.png)

![](images/vpc_creation/exports.png)

## Verification

### Subnets

```bash
aws ec2 describe-subnets --filters Name=vpc-id,Values=$VPC_ID \
  --query "sort_by(Subnets,&CidrBlock)[].[Tags[?Key=='Name']|[0].Value,CidrBlock,AvailabilityZone,MapPublicIpOnLaunch]" \
  --output table
```

```
|  capstone-public-a  |  10.20.0.0/24   |  us-east-1a |  True  |
|  capstone-public-b  |  10.20.1.0/24   |  us-east-1b |  True  |
|  capstone-private-a |  10.20.10.0/24  |  us-east-1a |  False |
|  capstone-private-b |  10.20.11.0/24  |  us-east-1b |  False |
```

The CIDRs match ADR 0003. Each AZ got one public and one private subnet: the template selects the first and second AZ that `Fn::GetAZs` returns, which in this account are `us-east-1a` and `us-east-1b`. Only the public subnets assign a public IPv4 address at launch.

![](images/vpc_creation/subnets.png)

The VPC's resource map in the console shows how the pieces connect:

![](images/vpc_creation/resource-map.png)

The map lists three route tables, not two. The third, `rtb-006e4aedce4e42dd0`, is the VPC's main route table, which AWS creates automatically with every VPC. It holds only the `local` route, and any subnet that is not explicitly associated with another route table falls back to it. All four of my subnets are explicitly associated, which the map shows as lines from each subnet to `capstone-rt-public` or `capstone-rt-private`, so the main route table is not used. Leaving it with no internet route is still the safe default: a subnet added later and forgotten would end up private, not public. The route table list in the console also shows a second main route table, `rtb-0c7b3936d7605308d`, which belongs to the default VPC (`172.31.0.0/16`).

### Route tables

```bash
for RT in capstone-rt-public capstone-rt-private; do
  echo "=== $RT"
  aws ec2 describe-route-tables --filters Name=vpc-id,Values=$VPC_ID Name=tag:Name,Values=$RT \
    --query "RouteTables[0].Routes[].[DestinationCidrBlock||DestinationPrefixListId,GatewayId,State]" --output table
  aws ec2 describe-route-tables --filters Name=vpc-id,Values=$VPC_ID Name=tag:Name,Values=$RT \
    --query "RouteTables[0].Associations[].SubnetId" --output text
done
```

```
=== capstone-rt-public
|  10.20.0.0/16 |  local                  |  active |
|  0.0.0.0/0    |  igw-0e1a9d0894423b1ee  |  active |
subnet-02b289ee118543953        subnet-0a69c44bfddf8ab6e
=== capstone-rt-private
|  10.20.0.0/16 |  local                   |  active |
|  pl-63a5400a  |  vpce-068b5902727223c6c  |  active |
subnet-0f425424b5ac1aa07        subnet-0590045aa8090293a
```

The public route table is associated with both public subnets and has two routes: `local` for traffic inside the VPC and `0.0.0.0/0` to the Internet Gateway for everything else. The private route table is associated with both private subnets and has no default route. Its second route has a prefix list, `pl-63a5400a`, as destination instead of a CIDR. A prefix list is a set of address ranges maintained by AWS, here the public ranges of S3 in `us-east-1`, and the route sends traffic for those ranges to the gateway endpoint `vpce-068b5902727223c6c`. Everything that is neither inside the VPC nor S3 has nowhere to go.

![](images/vpc_creation/rt-public-routes.png)

![](images/vpc_creation/rt-private-routes.png)

In the console the Route Origin column adds one detail: `local` is marked "Create Route Table", because AWS adds it automatically to every route table, while `0.0.0.0/0` and the prefix-list route are "Create Route", added by my template.

### Endpoint and Internet Gateway

```bash
aws ec2 describe-vpc-endpoints --filters Name=vpc-id,Values=$VPC_ID \
  --query "VpcEndpoints[].[ServiceName,VpcEndpointType,State]" --output table
aws ec2 describe-internet-gateways --filters Name=attachment.vpc-id,Values=$VPC_ID \
  --query "InternetGateways[].[InternetGatewayId,Attachments[0].State]" --output table
```

```
|  com.amazonaws.us-east-1.s3 |  Gateway |  available  |
|  igw-0e1a9d0894423b1ee |  available  |
```

The S3 endpoint is of type Gateway and available. A gateway endpoint works through the route table entry above and has no hourly charge, unlike an interface endpoint or a NAT gateway. The Internet Gateway shows `available` as its attachment state, which is how EC2 reports a gateway attached to a VPC.

![](images/vpc_creation/vpce.png)

The endpoint page confirms it belongs to `capstone-vpc`, serves `com.amazonaws.us-east-1.s3`, is of type Gateway, and is attached only to `capstone-rt-private`, the route table of the two private subnets. The public subnets do not need it, since they reach S3 through the Internet Gateway.

## Reachability test

The route tables show what should happen; this test checks that it does. I launched two `t3.micro` instances, one in `capstone-public-a` and one in `capstone-private-a`, both with `LabInstanceProfile` and a temporary security group `capstone-m1-test` that allows ICMP from inside the VPC only.

```bash
aws ec2 describe-instances --instance-ids $PUB_ID $PRIV_ID \
  --query "Reservations[].Instances[].[Tags[?Key=='Name']|[0].Value,PrivateIpAddress,PublicIpAddress]" --output table
```

```
|  m1-test-private|  10.20.10.134  |  None          |
|  m1-test-public |  10.20.0.155   |  32.197.48.23  |
```

The public instance got a public IPv4 address automatically; the private one did not.

### Which instance can reach AWS Systems Manager

`LabInstanceProfile` includes `AmazonSSMManagedInstanceCore` ([role_dissection.md](role_dissection.md)), so both instances run the SSM agent and try to register with Systems Manager. The agent has to reach the SSM service over the network to do that.

```bash
aws ssm describe-instance-information --query "InstanceInformationList[].[InstanceId,PingStatus]" --output table
```

```
|  i-0cb9f00261d0628db |  Online  |
```

Only the public instance (`i-0cb9f00261d0628db`) registered. The private instance (`i-054665e4edd936925`) has the same profile and the same agent, but its subnet has no route to the SSM service, so it never appears. This is the private subnet's isolation, seen from the outside.

### From inside the public instance

I opened a shell on the public instance with Session Manager (EC2 → `m1-test-public` → Connect → Session Manager), without an SSH key or an open port 22:

![](images/vpc_creation/public-shell.png)

`curl` to `https://aws.amazon.com` returned `HTTP/2 200`, so the public instance reaches the internet through the Internet Gateway. `ping` to the private instance at `10.20.10.134` got 3 of 3 replies at well under a millisecond, so traffic between the subnets works through the `local` route, and the security group rule for ICMP from `10.20.0.0/16` lets it in. The private instance is therefore reachable from inside the VPC but not from the internet, and it cannot reach the internet itself, which is what "internal access only" means in the task.

### Cleanup

```bash
aws ec2 terminate-instances --instance-ids $PUB_ID $PRIV_ID --query "TerminatingInstances[].CurrentState.Name"
aws ec2 wait instance-terminated --instance-ids $PUB_ID $PRIV_ID
aws ec2 delete-security-group --group-id $SG_ID
```

The test instances and the security group were created outside the stack. Removing them matters for two reasons: the instances cost money while running, and leftover instances or security groups in the VPC would block deleting the stack in the recreatability test.

## Error reference

These are the problems I ran into or expect when working with this stack, and what they mean.

`assumed-role/runserver/...` from `get-caller-identity` means the CLI is using the lab terminal host's role because no credentials are loaded; CloudShell avoids this. "Unable to load paramfile file://..." means the file is not where the command looks, which in CloudShell means it was not uploaded or the command was not run from `~/m1`. `ExpiredToken` means the session credentials ran out and the lab or CloudShell session needs restarting.

On the CloudFormation side, `AlreadyExistsException` on create means a stack with the same name still exists, often in `ROLLBACK_COMPLETE`, and has to be deleted first. `ROLLBACK_COMPLETE` itself means a resource failed; `describe-stack-events` filtered on `CREATE_FAILED` shows which and why. "Export ... cannot be deleted as it is in use by ..." means another stack still imports an output. `DependencyViolation` when deleting a subnet or the VPC means something created outside the stack, such as the test instances or security group, is still inside it.
