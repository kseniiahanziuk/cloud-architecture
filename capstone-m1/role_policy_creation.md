# Read-only policy and assumable role

Template: [`iac/iam-readonly.yaml`](iac/iam-readonly.yaml). The policy document on its own, for the simulator and the IAM policy editor: [`iac/viewer-policy.json`](iac/viewer-policy.json).

The template creates two resources. `ViewerPolicy` (`AWS::IAM::ManagedPolicy`, named `capstone-viewer`) is a customer-managed policy that lets its holder see which resources exist and how they are configured, without changing anything and without reading stored data. `ViewerRole` (`AWS::IAM::Role`, named `capstone-viewer-role`) carries that policy and can be assumed by one principal passed in as a parameter.

In the Learner Lab the policy can be created but the role cannot, so the stack fails and rolls back (see "Deployment in the sandbox fails"). The deliverable is the template, the evidence of the refusal and this explanation.

## What the policy would do

The `AllowViewMetadata` statement allows only Describe, List and Get-metadata actions:

- `ec2:Describe*`, `elasticloadbalancing:Describe*` and `autoscaling:Describe*`, to see instances, VPCs, subnets, route tables, security groups, load balancers and Auto Scaling groups;
- `cloudformation:Describe*`, `cloudformation:List*` and `cloudformation:GetTemplateSummary`, to see stacks, their resources, events and outputs;
- `s3:ListAllMyBuckets`, `s3:GetBucketLocation` and `s3:GetBucketTagging`, to see which buckets exist, where and how they are tagged, but not what is inside them;
- `dynamodb:DescribeTable` and `dynamodb:ListTables`, to see table definitions but not items;
- `cloudwatch:Describe*`, `cloudwatch:GetMetricData`, `cloudwatch:ListMetrics` and `logs:DescribeLogGroups`, to see alarms, metrics and log group names;
- `iam:GetRole`, `iam:ListRoles` and `iam:ListAttachedRolePolicies`, to see roles and which policies they carry.

None of these creates, modifies, deletes or tags anything.

The `DenyDataReads` statement explicitly denies `s3:GetObject*`, `dynamodb:GetItem`, `BatchGetItem`, `Query` and `Scan`, `secretsmanager:GetSecretValue`, `ssm:GetParameter*`, `logs:GetLogEvents` and `logs:FilterLogEvents`. Object contents, table items, secret values, parameter values and log lines stay unreadable.

### Why a custom list instead of AWS `ReadOnlyAccess` or `ViewOnlyAccess`

`ReadOnlyAccess` includes data reads such as `s3:GetObject` and `dynamodb:GetItem`, so "view only" would mean reading every stored value. `ViewOnlyAccess` is closer to metadata-only, but AWS maintains it and changes it over time, and the task asks me to create a policy. A short custom list fits on one screen and can be reviewed line by line.

### Why the explicit Deny

An explicit Deny overrides any Allow from any other policy on the same principal. If someone later attaches `ReadOnlyAccess` to `capstone-viewer-role` for convenience, the data reads in `DenyDataReads` stay blocked. Without the Deny, the "no data access" property would depend on nobody ever attaching a second policy. This is my main example for the control question on when to use allow and deny policies: Allow defines what a principal is meant to do, and Deny sets a boundary that must hold whatever else gets attached.

## The role

The trust policy lets one principal, given as the `TrustedPrincipalArn` parameter, call `sts:AssumeRole`, and only with the condition `aws:MultiFactorAuthPresent = true`, so the caller must have signed in with MFA. The role carries only `ViewerPolicy`, and `MaxSessionDuration` is 3600 seconds, so credentials obtained from it last at most an hour.

Passing `arn:aws:iam::<account>:root` as the principal does not mean "the root user". It delegates the decision to that account: any principal in it whose own policies allow `sts:AssumeRole` on this role can assume it. For a narrower trust, the parameter takes a specific role or user ARN.

## Validating the template

```bash
aws cloudformation validate-template --template-body file://iac/iam-readonly.yaml
cfn-lint iac/iam-readonly.yaml && echo "cfn-lint: no findings"
```

```json
{
    "Parameters": [
        {
            "ParameterKey": "TrustedPrincipalArn",
            "NoEcho": false,
            "Description": "ARN of the principal allowed to assume the role (e.g. arn:aws:iam::<account>:root)"
        }
    ],
    "Capabilities": [ "CAPABILITY_NAMED_IAM" ],
    "CapabilitiesReason": "The following resource(s) require capabilities: [AWS::IAM::ManagedPolicy]"
}
cfn-lint: no findings
```

CloudFormation accepted the syntax and found the one parameter. It also says the stack needs `CAPABILITY_NAMED_IAM`, because the template creates IAM resources with fixed names (`capstone-viewer`, `capstone-viewer-role`). That capability is an explicit acknowledgement that a deployment changes permissions in the account; without it CloudFormation refuses to start. `cfn-lint` checks more than syntax (property names, types, references) and found nothing.

I also pasted `viewer-policy.json` into the console's IAM policy editor (IAM → Policies → Create policy → JSON), which normally checks a policy with IAM Access Analyzer as you type:

![](images/role_policy_creation/policy-editor-validation.png)

The editor accepted the JSON but could not run its checks: it shows "Unexpected error ... not authorized to perform: access-analyzer:ValidatePolicy ... because no identity-based policy allows the access-analyzer:ValidatePolicy action". The counters below the editor (Security 0, Errors 0, Warnings 0, Suggestions 0) are therefore not a clean result; they are zero because the validation never ran. My session does not have Access Analyzer permissions, so in this lab policy validation has to come from CloudFormation, `cfn-lint` and the simulator. I cancelled the editor without creating the policy.

## Simulating the policy

The IAM policy simulator can evaluate a policy document without creating it:

```bash
aws iam simulate-custom-policy --policy-input-list "$(jq -c . iac/viewer-policy.json)" \
  --action-names ec2:DescribeVpcs s3:ListAllMyBuckets ec2:RunInstances ec2:CreateVpc s3:GetObject dynamodb:Scan \
  --query "EvaluationResults[].[EvalActionName,EvalDecision]" --output table
```

```
|  ec2:DescribeVpcs    |  allowed       |
|  s3:ListAllMyBuckets |  allowed       |
|  ec2:RunInstances    |  implicitDeny  |
|  ec2:CreateVpc       |  implicitDeny  |
|  s3:GetObject        |  explicitDeny  |
|  dynamodb:Scan       |  explicitDeny  |
```

The three outcomes show the three possible results of IAM policy evaluation. The two view actions are allowed because `AllowViewMetadata` lists them. `RunInstances` and `CreateVpc` are not mentioned in any statement, so nothing allows them and they fall to the default, an implicit deny. `GetObject` and `Scan` are explicitly denied by `DenyDataReads`. The difference between the last two groups is the point of the Deny statement: an implicit deny disappears as soon as some other policy allows the action, while an explicit deny holds regardless of what else is attached to the role.

My first attempt passed the file with `--policy-input-list file://iac/viewer-policy.json` and was rejected with `InvalidInput: Policy input list item 1 has invalid content` before any evaluation. The same document had been accepted by `iam:CreatePolicy` and by CloudFormation, so the policy itself was valid. A minimal one-line policy passed inline was accepted, and so was the same file once `jq -c` turned it into a single compact JSON string. I did not establish why the `file://` form failed for this command; passing the compact string works.

## Deploying the stack

```bash
aws cloudformation create-stack --stack-name capstone-iam-readonly \
  --template-body file://iac/iam-readonly.yaml \
  --parameters ParameterKey=TrustedPrincipalArn,ParameterValue=arn:aws:iam::${ACCOUNT_ID}:root \
  --capabilities CAPABILITY_NAMED_IAM
aws cloudformation wait stack-create-complete --stack-name capstone-iam-readonly
```

```
Waiter StackCreateComplete failed: Waiter encountered a terminal failure state:
For expression "Stacks[].StackStatus" we matched expected path: "ROLLBACK_COMPLETE" at least once
```

Console alternative: CloudFormation → Create stack → With new resources (standard) → upload `iam-readonly.yaml` → stack name `capstone-iam-readonly`, `TrustedPrincipalArn` = `arn:aws:iam::547147991686:root` → tick the IAM acknowledgement → Submit.

## Deployment in the sandbox fails

```bash
aws cloudformation describe-stack-events --stack-name capstone-iam-readonly \
  --query "reverse(StackEvents)[].[Timestamp,LogicalResourceId,ResourceStatus,ResourceStatusReason]" --output table
```

The events, oldest first (reasons shortened where marked `[...]`):

```
13:35:10.072  capstone-iam-readonly  CREATE_IN_PROGRESS    User Initiated
13:35:13.262  ViewerPolicy           CREATE_IN_PROGRESS
13:35:14.086  ViewerPolicy           CREATE_IN_PROGRESS    Resource creation Initiated
13:35:14.817  ViewerPolicy           CREATE_IN_PROGRESS    Eventual consistency check initiated
13:35:29.968  ViewerPolicy           CREATE_COMPLETE
13:35:30.350  ViewerRole             CREATE_IN_PROGRESS
13:35:31.181  ViewerRole             CREATE_IN_PROGRESS    Resource creation Initiated
13:35:32.694  ViewerRole             CREATE_FAILED         Resource handler returned message: "Encountered a permissions error
                                                           performing a tagging operation, please add required tag permissions. [...]
                                                           Resource handler returned message: "User: arn:aws:sts::547147991686:
                                                           assumed-role/voclabs/user5166191=khanziuk@kse.org.ua is not authorized to
                                                           perform: iam:CreateRole on resource: arn:aws:iam::547147991686:role/
                                                           capstone-viewer-role because no identity-based policy allows the
                                                           iam:CreateRole action (Service: Iam, Status Code: 403 [...])"
                                                           (HandlerErrorCode: UnauthorizedTaggingOperation)
13:35:33.003  capstone-iam-readonly  ROLLBACK_IN_PROGRESS  The following resource(s) failed to create: [ViewerRole]. Rollback requested by user.
13:35:34.635  ViewerRole             DELETE_IN_PROGRESS
13:35:35.209  ViewerRole             DELETE_IN_PROGRESS    The role with name capstone-viewer-role cannot be found. (Status Code: 404)
13:35:35.461  ViewerRole             DELETE_COMPLETE
13:35:35.781  ViewerPolicy           DELETE_IN_PROGRESS
13:35:36.878  ViewerPolicy           DELETE_COMPLETE
13:35:37.200  capstone-iam-readonly  ROLLBACK_COMPLETE
```

All times are 2026-10-31 UTC. The same events can be seen in the console under CloudFormation → Stacks → filter "Deleted" → `capstone-iam-readonly` → Events.

### Reading the events

CloudFormation created the resources in dependency order. `ViewerRole` references `ViewerPolicy`, so the policy came first, and it was created successfully: the policy existed in my account between 13:35:14 and 13:35:36. Most of that time was the "eventual consistency check", in which CloudFormation waits for the new policy to be visible across IAM before using it. This agrees with the role analysis, where `iam:CreatePolicy` was allowed for my session.

The role failed about a second after creation started. The headline of the message talks about a "tagging operation", and the handler error code is `UnauthorizedTaggingOperation`, but the actual cause is the inner message: `iam:CreateRole` is not allowed, with the implicit-deny wording "no identity-based policy allows". CloudFormation adds its own `aws:cloudformation:*` tags to every resource it creates (they are visible on a subnet in [change_sets_and_drift.md](change_sets_and_drift.md)), so the `CreateRole` request carried tags, and the handler appears to classify any 403 on such a request as a tagging problem. The headline is therefore misleading. Adding tag permissions would not help here, because `iam:CreateRole` itself is missing.

The denied identity in the message is `assumed-role/voclabs/...`, my own session. CloudFormation therefore ran with my permissions and not with a service role of its own, which matches the stack having no IAM role set.

After the failure CloudFormation rolled back everything it had created. "Rollback requested by user" is the default wording when a stack is created with the default on-failure behaviour; I did not request anything manually. Deleting the role returned 404 "cannot be found", which confirms the role never existed, so CloudFormation marked it as deleted and moved on. The policy was deleted, and the stack ended in `ROLLBACK_COMPLETE` 27 seconds after it started.

### Why the sandbox refuses it

My session role `voclabs` has two lab policies, and the simulator showed that `Pvoclabs1` allows `iam:CreatePolicy` but nothing allows `iam:CreateRole` ([role_dissection.md](role_dissection.md)). The split makes sense from the lab's point of view. A policy on its own grants nothing until it is attached to an identity, so letting students create policies is harmless. A role is an identity: its trust policy decides who can use it, and its attached policies decide what they can do. If I could create roles, I could create one with broad permissions and assume it, getting around every restriction the lab places on `voclabs`. For the legitimate cases where a service needs permissions, the lab provides `LabRole` and `LabInstanceProfile` instead.

## Cleaning up

```bash
aws cloudformation delete-stack --stack-name capstone-iam-readonly
aws cloudformation wait stack-delete-complete --stack-name capstone-iam-readonly && echo deleted
aws iam list-policies --scope Local --query "Policies[?PolicyName=='capstone-viewer'].Arn"
```

```
deleted
[]
```

A stack in `ROLLBACK_COMPLETE` keeps its name reserved until it is deleted, so this delete is needed before the template can be tried again. The empty list confirms that the rollback removed `capstone-viewer` and nothing was left behind.

## How it would be tested where roles can be created

As the trusted principal, signed in with MFA:

```bash
aws sts assume-role --role-arn arn:aws:iam::<account>:role/capstone-viewer-role \
  --role-session-name viewer-test --serial-number <mfa-device-arn> --token-code <123456>
# export the returned AccessKeyId, SecretAccessKey and SessionToken, then:
aws ec2 describe-vpcs                                  # works
aws ec2 create-vpc --cidr-block 10.99.0.0/16           # AccessDenied, implicit deny
aws s3 cp s3://<bucket>/<key> -                        # AccessDenied, explicit deny from DenyDataReads
```

In the console the same test is account menu → Switch role → account ID and role name `capstone-viewer-role`.
