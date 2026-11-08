# Change sets and drift detection

This document answers the control question "Change sets and drift detection: what does each of them show you, and when do you need which?" with three experiments on the `capstone-network` stack. All commands ran in CloudShell from `~/m1`; the full session is in [`change-sets-drift-session.txt`](command_outputs/change_sets_and_drift/change-sets-drift-session.txt).

Both tools compare the template with something, but they look in opposite directions:

| | Change set | Drift detection |
|---|---|---|
| Compares | a new template or new parameters with the stack as CloudFormation last deployed it | the stack's template with the real resources in the account right now |
| Answers | what will CloudFormation do if I apply this? | has anything been changed outside CloudFormation? |
| Timing | before a change | after the fact |
| Changes anything? | no, until it is executed | no, it only reports |

The table describes a standard change set. A drift-aware change set (section 3) combines both: it previews an update and also takes the actual state of the resources into account.

A change set is for changes I am about to make through CloudFormation. Drift detection is for changes someone made around it, for example by clicking in the console. In this lab the network stack lives for weeks between sessions, so both matter: drift detection before an update tells me whether someone has changed resources by hand since the last deployment, and the change set then tells me what the update itself would do.

## 1. A change set that modifies a resource in place

In PyCharm I added a tag `{ Key: milestone, Value: m1 }` to `PublicSubnetA` in `iac/network.yaml`, uploaded the file to CloudShell and created a change set from it:

```bash
aws cloudformation create-change-set --stack-name capstone-network --change-set-name add-tag \
  --template-body file://iac/network.yaml
aws cloudformation wait change-set-create-complete --stack-name capstone-network --change-set-name add-tag
aws cloudformation describe-change-set --stack-name capstone-network --change-set-name add-tag \
  --query "Changes[].ResourceChange.[Action,LogicalResourceId,Replacement]" --output table
```

```
|  Modify|  PublicSubnetA  |  False  |
```

CloudFormation compared the new template with the deployed one and found exactly one difference. The action is `Modify` and `Replacement` is `False`: a subnet's tags can be changed in place, so the subnet keeps its ID and nothing running in it would be affected. Nothing had changed in the account at this point.

Then I executed it:

```bash
aws cloudformation execute-change-set --stack-name capstone-network --change-set-name add-tag
aws cloudformation wait stack-update-complete --stack-name capstone-network && echo updated
aws cloudformation describe-stack-events --stack-name capstone-network --max-items 6 \
  --query "StackEvents[].[Timestamp,LogicalResourceId,ResourceStatus]" --output table
```

```
|  2026-10-31T14:16:10.275000+00:00 |  capstone-network |  UPDATE_COMPLETE                      |
|  2026-10-31T14:16:09.523000+00:00 |  capstone-network |  UPDATE_COMPLETE_CLEANUP_IN_PROGRESS  |
|  2026-10-31T14:16:07.559000+00:00 |  PublicSubnetA    |  UPDATE_COMPLETE                      |
|  2026-10-31T14:16:05.530000+00:00 |  PublicSubnetA    |  UPDATE_IN_PROGRESS                   |
|  2026-10-31T14:16:02.987000+00:00 |  capstone-network |  UPDATE_IN_PROGRESS                   |
|  2026-10-31T13:48:08.706000+00:00 |  capstone-network |  CREATE_COMPLETE                      |
```

The update touched only `PublicSubnetA`, as the change set predicted, and the whole stack update took about 7 seconds. `UPDATE_COMPLETE_CLEANUP_IN_PROGRESS` is the step where CloudFormation would delete resources that a replacement had made obsolete; here there were none.

The tag is now on the subnet:

![](images/change_sets_and_drift/subnet-tags-after-update.png)

Besides my three tags (`Name`, `tier`, `milestone`), the subnet carries three tags I never wrote: `aws:cloudformation:stack-name`, `aws:cloudformation:logical-id` and `aws:cloudformation:stack-id`. CloudFormation adds them to every resource it creates that supports tags, so that any resource can be traced back to its stack and to its name in the template. The `aws:` prefix is reserved, so these tags cannot be edited or removed by hand.

Two things surprised me here. First, the tag does not appear on the stack's Stack info tab: that tab shows stack-level tags, the ones passed to the stack itself, while this tag is a property of one resource inside it. Second, after execution the change set was gone:

```
An error occurred (ChangeSetNotFound) when calling the DescribeChangeSet operation: ChangeSet [add-tag] does not exist
```

CloudFormation deletes a change set once it is executed, together with any other change sets of that stack, since they were all computed against a version of the stack that no longer exists. A change set is a proposal; the record of what actually happened is the stack's event history above.

## 2. A change set that would replace resources (not executed)

To see the opposite case I proposed a new CIDR for one private subnet, overriding only that parameter and keeping the template as deployed:

```bash
aws cloudformation create-change-set --stack-name capstone-network --change-set-name change-cidr \
  --use-previous-template \
  --parameters ParameterKey=PrivateSubnetBCidr,ParameterValue=10.20.12.0/24 \
               ParameterKey=VpcCidr,UsePreviousValue=true \
               ParameterKey=PublicSubnetACidr,UsePreviousValue=true \
               ParameterKey=PublicSubnetBCidr,UsePreviousValue=true \
               ParameterKey=PrivateSubnetACidr,UsePreviousValue=true
aws cloudformation wait change-set-create-complete --stack-name capstone-network --change-set-name change-cidr
aws cloudformation describe-change-set --stack-name capstone-network --change-set-name change-cidr \
  --query "Changes[].ResourceChange.[Action,LogicalResourceId,Replacement]" --output table
```

```
|  Modify|  PrivateSubnetBRouteTableAssociation  |  True  |
|  Modify|  PrivateSubnetB                       |  True  |
```

This time `Replacement` is `True` for two resources. A subnet's address range cannot be changed after it is created, so CloudFormation would create a new subnet with the new CIDR and a new ID, and then delete the old one. The route table association refers to the subnet by ID, so it has to be recreated as well, even though I did not touch it in the template. The change set shows this knock-on effect, which is not obvious from the one-line parameter change.

In practice, executing this would mean that anything running in private subnet B (a shard, from M2 on) loses its subnet, and the `capstone-PrivateSubnetB` export would get a new value. CloudFormation would refuse the update while another stack imports that export. This is the kind of change a change set exists to catch before it happens, so I deleted it without executing:

```bash
aws cloudformation delete-change-set --stack-name capstone-network --change-set-name change-cidr
```

## 3. Drift detection

To create drift I changed a resource outside CloudFormation, adding a tag to the VPC directly through the EC2 API:

```bash
aws ec2 create-tags --resources $VPC_ID --tags Key=manual,Value=true
```

Then I asked CloudFormation to compare the stack with reality:

```bash
DRIFT_ID=$(aws cloudformation detect-stack-drift --stack-name capstone-network --query StackDriftDetectionId --output text)
sleep 20
aws cloudformation describe-stack-drift-detection-status --stack-drift-detection-id $DRIFT_ID \
  --query "[DetectionStatus,StackDriftStatus,DriftedStackResourceCount]" --output table
```

```
|  DETECTION_COMPLETE             |
|  DRIFTED                        |
|  1                              |
```

Drift detection runs in the background, which is why the command returns an ID and the result has to be fetched separately. The stack is `DRIFTED`, with one resource affected. Which one, and how:

```bash
aws cloudformation describe-stack-resource-drifts --stack-name capstone-network \
  --stack-resource-drift-status-filters MODIFIED \
  --query "StackResourceDrifts[].[LogicalResourceId,StackResourceDriftStatus,PropertyDifferences[].[PropertyPath,DifferenceType]]"
```

```json
[ [ "Vpc", "MODIFIED", [ [ "/Tags/0", "ADD" ] ] ] ]
```

The VPC is `MODIFIED`: compared with the template, its `Tags` property has an extra element. The `aws:cloudformation:*` tags were already on the VPC during the earlier `IN_SYNC` checks, so CloudFormation evidently leaves its own tags out of the comparison; only my manual tag counts as a difference.

This also shows why drift matters before an update. A standard change set, like the two in sections 1 and 2, compares the new template only with the template CloudFormation last deployed. It does not look at the resources themselves, so it would not have mentioned the manual tag, and I would have applied an update without knowing that the VPC had been changed by hand. I did not test what a standard update does to a tag that is not in the template, so I do not claim that the tag would be removed.

Since November 2025 CloudFormation also offers drift-aware change sets (`aws cloudformation create-change-set ... --deployment-mode REVERT_DRIFT`, or "Drift aware change set" in the console). They compare three states: the actual configuration of the resources, the last deployed template and the new template, and they bring drifted properties back to what the template says. According to the AWS documentation they leave tag keys that are not in the template untouched, so in this experiment the `manual` tag would have stayed, and they cannot fix drift on properties that can only be changed by replacing the resource. I did not use this mode in M1; the standard change set plus a separate drift check is what I demonstrated. Source: AWS CloudFormation User Guide, "Using drift-aware change sets", https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/drift-aware-change-sets.html

I removed the tag and ran detection again:

```bash
aws ec2 delete-tags --resources $VPC_ID --tags Key=manual
DRIFT_ID=$(aws cloudformation detect-stack-drift --stack-name capstone-network --query StackDriftDetectionId --output text)
sleep 20
aws cloudformation describe-stack-drift-detection-status --stack-drift-detection-id $DRIFT_ID \
  --query "[DetectionStatus,StackDriftStatus]" --output table
```

The console's Drifts page shows the result of that second check:

![](images/change_sets_and_drift/drift-in-sync.png)

The stack is back to `IN_SYNC`, checked at 16:24:27 local time (14:24:27 UTC), and every listed resource is `IN_SYNC`.

## What drift detection does not check

The page lists 9 resources, while the stack has 15. As the console notes, only resource types that support drift detection appear. The six missing ones are `InternetGatewayAttachment`, the four `SubnetRouteTableAssociation` resources and `S3GatewayEndpoint`. A manual change to any of them, such as moving a private subnet to the public route table in the console, would not be reported as drift, even though it would turn a private subnet into a public one. Drift detection is a useful check, but not a guarantee that the account matches the template; for those resources the route table checks from [vpc_creation.md](vpc_creation.md) remain the way to verify.
