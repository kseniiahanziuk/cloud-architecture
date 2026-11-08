# Recreatability test

The task is to tear the whole stack down, bring it back from IaC alone, and record how long it took and what broke on the first attempt.

"The whole stack" here is `capstone-network`. The other M1 template, `iam-readonly.yaml`, cannot be deployed in this lab ([role_policy_creation.md](role_policy_creation.md)), so it has nothing to tear down. All commands ran in CloudShell from `~/m1`, using the same `iac/network.yaml` that is in the repository, including the `milestone` tag added in [change_sets_and_drift.md](change_sets_and_drift.md). Full session: [`recreatability-session.txt`](command_outputs/recreatability_test/recreatability-session.txt).

## Before the teardown

A stack can only be deleted cleanly if nothing outside it depends on it. I checked the two things that would block the delete:

```bash
aws cloudformation list-imports --export-name capstone-VpcId 2>&1 | tail -1
aws ec2 describe-instances --filters Name=vpc-id,Values=$VPC_ID Name=instance-state-name,Values=pending,running,stopping,stopped \
  --query "Reservations[].Instances[].InstanceId"
```

```
An error occurred (ValidationError) when calling the ListImports operation: Export 'capstone-VpcId' is not imported by any stack.
[]
```

The error is the answer I wanted: no other stack imports the VPC export, so CloudFormation will not refuse the delete to protect an importer. The empty list means no instances are left in the VPC; the test instances from the reachability test had already been terminated. An instance still running in a subnet would make the subnet delete fail with `DependencyViolation`.

The resources at this point were those of the first deployment, documented in [vpc_creation.md](vpc_creation.md), with VPC `vpc-022e771f4fbc83e06`.

## Teardown

```bash
date -u                                                            # 14:48:51 UTC
aws cloudformation delete-stack --stack-name capstone-network
time aws cloudformation wait stack-delete-complete --stack-name capstone-network
                                                                   # real 0m30.925s
date -u                                                            # 14:49:23 UTC
aws ec2 describe-vpcs --filters Name=tag:Name,Values=capstone-vpc --query "Vpcs[].VpcId"
```

```
[]
```

The delete took 31 seconds. CloudFormation deletes resources in reverse dependency order, so the associations and the default route go before the subnets and route tables, and the VPC goes last; I did not capture the delete events, so this is the documented behaviour rather than something I observed here. The VPC lookup returning an empty list confirms that `capstone-vpc` no longer exists.

The console agrees. With the filter set to "Deleted", the stack list shows `capstone-network` as `DELETE_COMPLETE`:

![](images/recreatability_test/stack-delete-complete.png)

and the VPC list contains only the default VPC (`172.31.0.0/16`):

![](images/recreatability_test/vpc-gone.png)

## Recreating from the template alone

The only input was the template from the repository, with its default parameters. No IDs, names or values were typed in by hand.

```bash
date -u                                                            # 14:50:48 UTC
time aws cloudformation deploy --stack-name capstone-network --template-file iac/network.yaml
                                                                   # real 1m6.829s
date -u                                                            # 14:51:55 UTC
```

```
Waiting for changeset to be created..
Waiting for stack create/update to complete
Successfully created/updated stack - capstone-network
```

`aws cloudformation deploy` works through a change set: it creates one, waits for it, and executes it. That is why the first stack event is `REVIEW_IN_PROGRESS`, the state of a stack that exists only as a change set:

```bash
aws cloudformation describe-stack-events --stack-name capstone-network \
  --query "reverse(StackEvents)[].[Timestamp,LogicalResourceId,ResourceStatus]" --output table
```

```
14:50:49.398  capstone-network                     REVIEW_IN_PROGRESS
14:50:54.796  capstone-network                     CREATE_IN_PROGRESS
14:50:56.572  InternetGateway                      CREATE_IN_PROGRESS
14:50:56.572  Vpc                                  CREATE_IN_PROGRESS
14:51:10.067  Vpc                                  CREATE_COMPLETE
14:51:10.414  PrivateRouteTable                    CREATE_IN_PROGRESS
   ...        (subnets, route tables, gateway attachment start in parallel)
14:51:13.187  InternetGatewayAttachment            CREATE_COMPLETE
14:51:14.711  PublicSubnetB                        CREATE_COMPLETE   (last of the four subnets)
14:51:15.417  S3GatewayEndpoint                    CREATE_COMPLETE
14:51:16.833  PublicSubnetBRouteTableAssociation   CREATE_COMPLETE   (last of the four associations)
14:51:22.138  PrivateRouteTable                    CREATE_COMPLETE
14:51:24.004  PublicDefaultRoute                   CREATE_COMPLETE
14:51:25.679  capstone-network                     CREATE_COMPLETE
```

(Shortened; the full table is in the session file.)

Measured by CloudFormation itself, the stack took 30.9 seconds from `CREATE_IN_PROGRESS` to `CREATE_COMPLETE`, or 36.3 seconds including the change set review. The `time` measurement of 67 seconds is longer because the CLI checks the stack status at intervals and only notices completion at its next check; it is the time I waited, not the time CloudFormation worked.

The order is the same as in the first deployment: the VPC and the Internet Gateway first, everything that needs the VPC ID after it, and the default route last because it waits for the public route table and the gateway attachment.

## After the rebuild

```bash
aws cloudformation describe-stack-resources --stack-name capstone-network \
  --query "StackResources[].[LogicalResourceId,PhysicalResourceId]" --output table
```

The same 15 logical resources exist again, each with a new physical ID:

| Logical ID | First deployment | After recreation |
|---|---|---|
| `Vpc` | `vpc-022e771f4fbc83e06` | `vpc-067105188035b3bbe` |
| `InternetGateway` | `igw-0e1a9d0894423b1ee` | `igw-028634fe713d20c75` |
| `PublicSubnetA` | `subnet-0a69c44bfddf8ab6e` | `subnet-04bd1a4e3dc286ba7` |
| `PublicSubnetB` | `subnet-02b289ee118543953` | `subnet-0720860c43b3aa239` |
| `PrivateSubnetA` | `subnet-0f425424b5ac1aa07` | `subnet-02aa6db6b03fbfdb2` |
| `PrivateSubnetB` | `subnet-0590045aa8090293a` | `subnet-02ffd0ee5bd449a41` |
| `PublicRouteTable` | `rtb-02a477aa722d1450c` | `rtb-0c79740d42adc5c28` |
| `PrivateRouteTable` | `rtb-08a7f5b1b82311398` | `rtb-092733b086cd6ff96` |
| `S3GatewayEndpoint` | `vpce-068b5902727223c6c` | `vpce-09ec667049afaf309` |

The four route table associations and the default route also have new IDs (see the session file). This is why the M2 stack must import the network IDs through the `capstone-*` exports instead of hardcoding them: after a rebuild every ID is different, while the export names stay the same.

I repeated the checks from [vpc_creation.md](vpc_creation.md) on the new stack:

```
|  capstone-public-a  |  10.20.0.0/24   |  us-east-1a |  True  |
|  capstone-public-b  |  10.20.1.0/24   |  us-east-1b |  True  |
|  capstone-private-a |  10.20.10.0/24  |  us-east-1a |  False |
|  capstone-private-b |  10.20.11.0/24  |  us-east-1b |  False |

=== capstone-rt-public
|  10.20.0.0/16 |  local                  |  active |
|  0.0.0.0/0    |  igw-028634fe713d20c75  |  active |
subnet-04bd1a4e3dc286ba7        subnet-0720860c43b3aa239
=== capstone-rt-private
|  10.20.0.0/16 |  local                   |  active |
|  pl-63a5400a  |  vpce-09ec667049afaf309  |  active |
subnet-02aa6db6b03fbfdb2        subnet-02ffd0ee5bd449a41

|  com.amazonaws.us-east-1.s3 |  Gateway |  available  |
|  igw-028634fe713d20c75 |  available  |
```

Everything matches the first deployment apart from the IDs: the same CIDRs in the same AZs, public IPv4 on launch only for the public subnets, the public route table with its route to the new Internet Gateway, the private route table with only `local` and the S3 prefix list, and the endpoint and gateway available. The prefix list `pl-63a5400a` is the same as before, because it is maintained by AWS for S3 in `us-east-1` and does not belong to my stack.

## What broke on the first attempt

Nothing. Both the teardown and the rebuild succeeded on the first try, without manual steps or retries.

I think there are three reasons. The template has no hardcoded IDs or Availability Zone names: resources refer to each other with `!Ref`, and the AZs come from `Fn::GetAZs`. Everything in the VPC was created by the stack, and the only resources I had created by hand (two test instances and a security group) were removed before the teardown. And no other stack imported the exports yet, so nothing protected them from deletion.

That last point will change in M2. Once the application stack imports `capstone-VpcId` and the subnet IDs, deleting the network stack first will fail. The teardown order will have to be application stack first, network stack second, as noted in ADR 0002.

## Summary

| Measurement | Result |
|---|---|
| Teardown (`wait stack-delete-complete`) | 31 s |
| Rebuild, CloudFormation events (`CREATE_IN_PROGRESS` → `CREATE_COMPLETE`) | 30.9 s (36.3 s including the change set) |
| Rebuild, wall clock (`time aws cloudformation deploy`) | 67 s |
| Manual steps needed | none |
| What broke on the first attempt | nothing |

The network stack can be destroyed and rebuilt from `iac/network.yaml` alone in about two minutes, producing the same network with new resource IDs.

After the test I ran the end-of-session checks: no running instances, no NAT gateways and no load balancers in the account, so nothing billable was left running apart from the stack's free resources.
