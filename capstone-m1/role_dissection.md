# Dissecting the lab roles

The task asks what the LabRole allows, what it denies, and how I found out. While doing it I ran into three different identities, and most of the confusion in the first attempt came from mixing them up, so I keep them apart here:

1. `runserver`, the role of the machine that hosts the Learner Lab's built-in terminal (Part 0).
2. `voclabs`, the role I actually work as in the console, CloudShell and the CLI (Part 1).
3. `LabRole`, a role the lab creates for AWS services to act on my behalf (Part 2).

I used four sources. The IAM console shows which policies are attached and, for AWS managed policies, their JSON. The CLI gives exact error messages, and the wording of an AccessDenied tells me whether a permission is simply missing ("no identity-based policy allows", an implicit deny) or blocked on purpose ("with an explicit deny in ...", which also names the policy). Dry runs (`--dry-run`) test EC2 actions without creating anything. The IAM policy simulator evaluates a role's policies for given actions and names the policy that matched, which is the only way I could learn what the lab's own policies contain, since reading them directly is denied. The Learner Lab README describes the restrictions in general terms.

The later commands were run in AWS CloudShell, which uses my console session, so no credentials had to be copied. Raw outputs are in [`command_outputs/role_dissection/`](command_outputs/role_dissection/) (the whole CloudShell session is in [`cloudshell-session.txt`](command_outputs/role_dissection/cloudshell-session.txt)), screenshots in [`images/role_dissection/`](images/role_dissection/).

---

# Part 0: `runserver`, the terminal host

My first commands ran in the lab's built-in terminal before I had loaded my session credentials:

```bash
aws sts get-caller-identity
```

```json
{
    "UserId": "AROAQQ2PL2HSJWQWQK2D7:i-0cc32c40b60004779",
    "Account": "036136800740",
    "Arn": "arn:aws:sts::036136800740:assumed-role/runserver/i-0cc32c40b60004779"
}
```

The ARN says I was a session of a role called `runserver`, and the session name is an EC2 instance ID. The terminal had no credentials file, so the AWS CLI fell back to the credentials of the instance it runs on. That makes this the identity of the machine behind the terminal, not mine.

The account is also different. `runserver` lives in account `036136800740`, while my console shows account `5471-4799-1686` (see Part 1). So the terminal host is not even in my lab account; it belongs to the platform that runs the lab.

Every IAM read I tried from there failed in the same way, for example:

```
User: arn:aws:sts::036136800740:assumed-role/runserver/i-0cc32c40b60004779 is not authorized to perform:
iam:GetRole on resource: role LabRole because no identity-based policy allows the iam:GetRole action
```

The same implicit deny came back for `iam:ListAttachedRolePolicies` on `voclabs` and on `LabRole`, and for `iam:ListRolePolicies` on `LabRole`. Full output: [`runserver-attempts.txt`](command_outputs/role_dissection/runserver-attempts.txt). These errors only show that the terminal host has almost no IAM permissions. They say nothing about `voclabs` or `LabRole`, and since the role is in another account it could not have read my roles anyway.

One more call failed because of my own mistake rather than a permission: I passed the STS session ARN to `aws iam get-policy --policy-arn`, which expects an IAM policy ARN such as `arn:aws:iam::<account>:policy/<name>`, so the CLI answered "Invalid service in ARN".

After this I loaded the session credentials from AWS Details into `~/.aws/credentials` and later switched to CloudShell. Everything below runs as `voclabs`.

---

# Part 1: `voclabs`, my session role

## Who I am

```bash
aws sts get-caller-identity
```

```json
{
    "UserId": "AROAX6ZEPZKDE25P3BQYR:user5166191=khanziuk@kse.org.ua",
    "Account": "547147991686",
    "Arn": "arn:aws:sts::547147991686:assumed-role/voclabs/user5166191=khanziuk@kse.org.ua"
}
```

I am a session of the role `voclabs` in account `547147991686`. The session name is my AWS Academy user and e-mail. There is no IAM user behind it: the lab signs me in through federation and hands me temporary credentials for this role, which is why the keys in AWS Details change every session.

The console says the same. The account menu shows the federated user `voclabs/user5166191=khanziuk@kse.org.ua` and account ID `5471-4799-1686`, which matches the CLI. The account name and account colour fields show "Access denied", so my role cannot read account-level settings.

![](images/role_dissection/session-identity-console.png)

## Which policies it has

```bash
aws iam list-attached-role-policies --role-name voclabs
aws iam list-role-policies --role-name voclabs
```

```json
{
    "AttachedPolicies": [
        { "PolicyName": "Pvoclabs2", "PolicyArn": "arn:aws:iam::547147991686:policy/Pvoclabs2" },
        { "PolicyName": "Pvoclabs1", "PolicyArn": "arn:aws:iam::547147991686:policy/Pvoclabs1" }
    ]
}
{
    "PolicyNames": []
}
```

`voclabs` has two customer-managed policies, `Pvoclabs1` and `Pvoclabs2`, created in my account by the lab, and no inline policies.

I tried to read their contents:

```bash
aws iam get-policy --policy-arn arn:aws:iam::$ACCOUNT_ID:policy/Pvoclabs1
aws iam get-policy --policy-arn arn:aws:iam::$ACCOUNT_ID:policy/Pvoclabs2
```

```
not authorized to perform: iam:GetPolicy on resource: policy arn:aws:iam::547147991686:policy/Pvoclabs1
with an explicit deny in an identity-based policy: arn:aws:iam::547147991686:policy/Pvoclabs2

not authorized to perform: iam:GetPolicy on resource: policy arn:aws:iam::547147991686:policy/Pvoclabs2
with an explicit deny in an identity-based policy: arn:aws:iam::547147991686:policy/Pvoclabs2
```

Both are explicit denies, and the error names the policy responsible: `Pvoclabs2` contains a Deny statement that stops me from reading my own policies, including itself. This is deliberate. The lab lets me list which policies I have, but hides what is in them. (The second error in the output, "argument --version-id: expected one argument", is only a consequence: `get-policy` failed, so the version ID for `get-policy-version` came back empty.)

Because the text is hidden, everything below about my permissions comes from testing actions and from the policy simulator.

## What it allows

### Dry runs

```bash
AMI=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
      --query Parameter.Value --output text)
aws ec2 create-vpc --dry-run --cidr-block 10.99.0.0/16
aws ec2 run-instances --dry-run --image-id $AMI --instance-type t3.micro
```

```
An error occurred (DryRunOperation) when calling the CreateVpc operation: Request would have succeeded, but DryRun flag is set.
An error occurred (DryRunOperation) when calling the RunInstances operation: Request would have succeeded, but DryRun flag is set.
```

`DryRunOperation` is reported as an error, but it means the opposite: AWS checked my permissions, found them sufficient, and stopped only because of the dry-run flag. So I can create VPCs and launch `t3.micro` instances in `us-east-1`, which is everything the M1 network stack and the M2 nodes need. Reading the AMI ID from Systems Manager Parameter Store also worked, since the first line had to succeed for the other two to run.

### Policy simulator

```bash
aws iam simulate-principal-policy \
  --policy-source-arn arn:aws:iam::$ACCOUNT_ID:role/voclabs \
  --action-names iam:CreateRole iam:CreatePolicy ec2:CreateVpc ec2:RunInstances s3:GetObject \
  --query "EvaluationResults[].[EvalActionName,EvalDecision,MatchedStatements[0].SourcePolicyId]" --output table
```

```
|  iam:CreateRole  |  implicitDeny  |  None       |
|  iam:CreatePolicy|  allowed       |  Pvoclabs1  |
|  ec2:CreateVpc   |  allowed       |  Pvoclabs1  |
|  ec2:RunInstances|  allowed       |  Pvoclabs1  |
|  s3:GetObject    |  allowed       |  Pvoclabs1  |
```

The simulator can read policies that I cannot, so it fills the gap left by the explicit deny above. `Pvoclabs1` is the policy that grants my working permissions: VPCs, instances, S3 object reads, and also creating IAM policies. `Pvoclabs2` does not show up as the source of any Allow here; what I know about it is the deny on reading policies.

### Creating an IAM policy, for real

The simulator said `iam:CreatePolicy` is allowed, so I tested it with the view-only policy from this milestone and deleted it right after:

```bash
aws iam create-policy --policy-name probe-policy --policy-document file://viewer-policy.json
aws iam delete-policy --policy-arn arn:aws:iam::$ACCOUNT_ID:policy/probe-policy
```

```json
{
    "Policy": {
        "PolicyName": "probe-policy",
        "Arn": "arn:aws:iam::547147991686:policy/probe-policy",
        "DefaultVersionId": "v1",
        "AttachmentCount": 0,
        "IsAttachable": true,
        "CreateDate": "2026-10-31T13:12:23+00:00"
    }
}
```

It worked, and the delete returned nothing, which is how a successful delete looks. So in this lab I can create customer-managed policies; I just cannot create a role to attach them to (next section). I had expected all IAM writes to be refused, and this was wrong.

## What it denies

### Creating IAM roles

```bash
aws iam create-role --role-name probe-role --assume-role-policy-document file:///tmp/trust.json
```

```
not authorized to perform: iam:CreateRole on resource: arn:aws:iam::547147991686:role/probe-role
because no identity-based policy allows the iam:CreateRole action
```

The real call and the simulator agree: `iam:CreateRole` is an implicit deny, with no policy granting it. This is the restriction that matters for the read-only task in [role_policy_creation.md](role_policy_creation.md): the policy part of that template could be created, but the role cannot, so the stack fails as a whole. It is also why EC2 instances here have to use the existing `LabInstanceProfile`.

Taken together, the two IAM results make sense. Creating a policy is harmless on its own, because a policy grants nothing until it is attached to an identity. Creating a role is where a student could give AWS services, or themselves through a trust policy, more power than the lab intends, so that is the step that is blocked.

### Larger instance types

```bash
aws ec2 run-instances --dry-run --image-id $AMI --instance-type m5.4xlarge
```

```
An error occurred (UnauthorizedOperation) when calling the RunInstances operation: You are not authorized to perform this operation.
```

The same call that was allowed for `t3.micro` is refused for `m5.4xlarge`. The only difference is the instance type, so the permission to launch instances depends on the instance type, which matches the Learner Lab README's restriction on instance sizes. The simulator reported `ec2:RunInstances` as allowed because I did not pass an instance type to it, so it could not evaluate that condition. The error text does not say whether the refusal is implicit or explicit.

### Other regions

```bash
aws ec2 describe-vpcs --region us-west-2 --query "Vpcs[].VpcId"
aws ec2 describe-vpcs --region us-west-1 --query "Vpcs[].VpcId"
```

```
[
    "vpc-003cda7c005d37fce"
]

not authorized to perform: ec2:DescribeVpcs because no identity-based policy allows the ec2:DescribeVpcs action
```

In `us-west-2` I can see the default VPC; in `us-west-1` even this harmless read is refused. That matches the README, which limits the lab to `us-east-1` and `us-west-2`. The wording in `us-west-1` is an implicit deny, so the region limit is not a Deny statement: the Allow statements in my policy apply only in the two permitted regions, and everywhere else nothing allows anything.

### Reading the lab's policies

As shown above, reading `Pvoclabs1` and `Pvoclabs2` is an explicit deny from `Pvoclabs2`. Reading `LabRole`'s `VocLabPolicy1`–`3` is also an explicit deny, this time from `Pvoclabs1` (Part 2).

---

# Part 2: `LabRole`

## What it is

`LabRole` is not the role I work as. Since I cannot create roles, the lab provides this one so that AWS services can act inside my account, for example an EC2 instance that needs to read from S3, or CloudFormation deploying resources.

## Where it sits among the account's roles

IAM → Roles lists 25 roles in my account; the first page of 20 is below.

![](images/role_dissection/iam_roles.png)

Three groups are visible. Most entries are service-linked roles (`AWSServiceRoleFor...`), which AWS services create for themselves and which only that service can assume; I cannot edit or use them. Two of them show last activity 1451 and 928 days ago, so this AWS account existed long before my lab started on 31 October: the Learner Lab hands out an existing account, not a new one. The second group is roles created for specific services by name, such as the `EMR_...` roles and `myRedshiftRole`. The third group is the lab's own roles, whose names start with the `cloudlab` prefix `c235010a5906184l18043995t1w547147...`; the visible ones are trusted by EKS, EC2 and Lambda, and the Lambda one was used an hour before the screenshot, which suggests the lab runs a function of its own in my account. `LabRole` appears near the end with trusted entity "Account: 547147991686": the column summarises the trust policy by one of its principals, here the account-level entry for `LabRole` trusting itself; the 52 trusted services appear only in the role's details and in `get-role`. My own session role `voclabs` is not on this page; the list continues on page 2.

## Role details

```bash
aws iam get-role --role-name LabRole
```

Full output: [`labrole-get-role.json`](command_outputs/role_dissection/labrole-get-role.json).

The role was created on 2026-10-31 at 10:59:56 UTC, when my lab environment was provisioned. It carries a tag `cloudlab = c235010a5906184l18043995t1w547147991686`, the same string that prefixes the names of its `VocLabPolicy` policies, which marks it as a resource managed by the lab platform. `MaxSessionDuration` is 3600 seconds, so credentials a service gets from this role last at most one hour and are renewed automatically. `RoleLastUsed` is empty: no service has used it yet, which is expected because I have not launched anything.

## Who can assume it

The trust policy allows `sts:AssumeRole` to two kinds of principals.

The first is `LabRole` itself. A session that already runs as `LabRole` may assume it again. My `voclabs` role is not listed, so I cannot assume `LabRole` from the console or CLI; I can only hand it to a service.

The second is a list of 52 AWS services. The ones that matter for this project are `ec2.amazonaws.com` (instances through `LabInstanceProfile`), `ecs.amazonaws.com` and `ecs-tasks.amazonaws.com` (containers), `lambda.amazonaws.com`, `cloudformation.amazonaws.com` (it can use `LabRole` as a service role), `autoscaling.amazonaws.com` and `application-autoscaling.amazonaws.com` (M5), `elasticloadbalancing.amazonaws.com`, `logs.amazonaws.com` and `events.amazonaws.com` (M4 monitoring), and `dynamodb.amazonaws.com`.

My first look at the trust policy came from `aws iam list-instance-profiles-for-role`, which embeds the role, and that copy listed only 32 services, without `ec2`, `lambda`, `ecs-tasks` or `elasticloadbalancing`. `get-role` returns 52, including all of them. I trust `get-role`, since it reads the role directly; I do not know why the copy embedded in the instance-profile response is shorter. Both outputs are saved ([`labrole-instance-profiles.json`](command_outputs/role_dissection/labrole-instance-profiles.json) and `labrole-get-role.json`). The practical point is settled: EC2 can assume `LabRole`, so `LabInstanceProfile` will work in M2.

## Which policies it has

```bash
aws iam list-attached-role-policies --role-name LabRole
aws iam list-role-policies --role-name LabRole
```

Seven policies are attached and there are no inline policies. Four are AWS managed: `AmazonSSMManagedInstanceCore`, `AmazonEKSClusterPolicy`, `AmazonEC2ContainerRegistryReadOnly` and `AmazonEKSWorkerNodePolicy`. Three are customer managed, created by the lab: `VocLabPolicy1`, `VocLabPolicy2` and `VocLabPolicy3` (full names start with the `cloudlab` tag value and end with a random suffix, the naming pattern CloudFormation uses for resources it names itself). The CloudFormation console confirms this: my account has a stack named `c235010a5906184l18043995t1w547147991686`, the same string as the tag, created at 10:59:49 UTC, seven seconds before `LabRole` (10:59:56 UTC). That is the lab's own stack, and it is what creates `LabRole`, `LabInstanceProfile` and the `VocLabPolicy` policies (screenshot in [vpc_creation.md](vpc_creation.md)).

I could not read the three lab policies:

```
not authorized to perform: iam:GetPolicy on resource: policy arn:aws:iam::547147991686:policy/c235010a...-VocLabPolicy1-HzfOPCz29qyZ
with an explicit deny in an identity-based policy: arn:aws:iam::547147991686:policy/Pvoclabs1
```

The same explicit deny from `Pvoclabs1` came back for `VocLabPolicy2` and `VocLabPolicy3`. So `Pvoclabs1` grants my working permissions but also hides `LabRole`'s policies from me.

## What it allows

### AWS managed policies

These are public and readable in the console.

`AmazonSSMManagedInstanceCore` lets an instance register with AWS Systems Manager: it grants `ssm:UpdateInstanceInformation`, association and inventory actions, `ssm:GetParameter` and `ssm:GetParameters`, and the `ssmmessages` channel actions. In practice an instance launched with `LabInstanceProfile` can be opened in Session Manager without an SSH key or an open port 22, and can read values from Parameter Store, which will be useful for M2 configuration.

![](images/role_dissection/AmazonSSMManagedInstanceCore.png)

`AmazonEC2ContainerRegistryReadOnly` allows `ecr:GetAuthorizationToken`, `ecr:BatchGetImage`, `ecr:GetDownloadUrlForLayer` and the ECR Describe/List actions on all repositories. That is enough to pull container images from ECR, but not to push them.

![](images/role_dissection/AmazonEC2ContainerRegistryReadOnly.png)

`AmazonEKSClusterPolicy` is what the EKS control plane needs to manage a cluster. The part visible in my screenshot contains EC2 Describe actions and a long list of Elastic Load Balancing actions, including creating, modifying and deleting load balancers, listeners and target groups. The rest of the policy (lines 1–34 and after 62) is not in the screenshot.

![](images/role_dissection/AmazonEKSClusterPolicy.png)

`AmazonEKSWorkerNodePolicy` contains a single statement that allows EC2 Describe actions on instances, instance types, route tables, security groups, subnets, volumes and VPCs, plus `eks:DescribeCluster` and `eks-auth:AssumeRoleForPodIdentity`. It is what a Kubernetes worker node needs to join an EKS cluster. It grants no write actions.

![](images/role_dissection/AmazonEKSWorkerNodePolicy.png)

### Lab policies, through the simulator

```bash
aws iam simulate-principal-policy \
  --policy-source-arn arn:aws:iam::$ACCOUNT_ID:role/LabRole \
  --action-names iam:CreateRole iam:CreatePolicy ec2:CreateVpc ec2:RunInstances s3:GetObject s3:PutObject \
  --query "EvaluationResults[].[EvalActionName,EvalDecision,MatchedStatements[0].SourcePolicyId]" --output table
```

```
|  iam:CreateRole  |  implicitDeny |  None                                  |
|  iam:CreatePolicy|  allowed      |  ...-VocLabPolicy2-ODuJ8U0ozUtJ        |
|  ec2:CreateVpc   |  allowed      |  ...-VocLabPolicy1-HzfOPCz29qyZ        |
|  ec2:RunInstances|  allowed      |  ...-VocLabPolicy1-HzfOPCz29qyZ        |
|  s3:GetObject    |  allowed      |  ...-VocLabPolicy1-HzfOPCz29qyZ        |
|  s3:PutObject    |  allowed      |  ...-VocLabPolicy1-HzfOPCz29qyZ        |
```

`VocLabPolicy1` is the broad one: it covers EC2 (including creating VPCs and launching instances) and both reading and writing S3 objects. For M2 this means an instance with `LabInstanceProfile` can download build artifacts from S3 and upload snapshots. `VocLabPolicy2` is where IAM policy creation comes from. `VocLabPolicy3` did not match any of the actions I tested, so I cannot say what it contains.

## What it denies

`LabRole` cannot create IAM roles: the simulator returns an implicit deny with no matching statement, the same as for my session. It cannot be assumed by any principal outside its trust policy, including my own session. Beyond that, like every role, it is implicitly denied whatever none of its seven policies allows, and since three of them are unreadable, I can only establish such denies one action at a time with the simulator.

---

# Summary

| | `runserver` | `voclabs` (my session) | `LabRole` |
|---|---|---|---|
| Account | `036136800740` (lab platform) | `547147991686` (my lab) | `547147991686` |
| Who uses it | the terminal host instance | me, in console, CloudShell and CLI | 52 AWS services (EC2 via `LabInstanceProfile`), and itself |
| Policies | unknown | `Pvoclabs1`, `Pvoclabs2`, no inline | 4 AWS managed + `VocLabPolicy1`–`3`, no inline |
| Allows (verified) | `sts:GetCallerIdentity` | listing IAM role policies, `ec2:CreateVpc`, `ec2:RunInstances` (t3.micro), `s3:GetObject`, `iam:CreatePolicy` (tested for real), `ssm:GetParameter` | `ec2:CreateVpc`, `ec2:RunInstances`, `s3:GetObject`, `s3:PutObject`, `iam:CreatePolicy`; SSM agent and Session Manager, ECR pull, ELB management |
| Denies (verified) | IAM reads (implicit) | `iam:CreateRole` (implicit), reading the lab policies (explicit, `Pvoclabs1`/`Pvoclabs2`), large instance types, regions other than `us-east-1`/`us-west-2` (implicit), account settings | `iam:CreateRole` (implicit), assumption by principals outside its trust policy |
| How found | CLI errors | CLI, dry runs, real calls, simulator, console | CLI, simulator, console (managed policy JSON) |

## Read directly, inferred, and not established

Read directly: my identity and account; the lab's own CloudFormation stack, named after the `cloudlab` tag; the policies attached to `voclabs` and `LabRole`; `LabRole`'s details and full trust policy; the JSON of the four AWS managed policies; the explicit denies on reading the lab policies and which policy issues them; the results of real calls (`create-policy` succeeded, `create-role` failed, region and instance-type tests).

Inferred: which lab policy grants which permission, from the simulator's matched statements rather than from the policy text; that the instance-type limit is a condition on `ec2:RunInstances`, from comparing the `t3.micro` and `m5.4xlarge` dry runs; that the region limit is built into the Allow statements, from the implicit-deny wording.

Not established: the full text of `Pvoclabs1`, `Pvoclabs2` and `VocLabPolicy1`–`3`, which the lab hides on purpose; what `VocLabPolicy3` grants; whether the instance-type refusal is an implicit or an explicit deny.
