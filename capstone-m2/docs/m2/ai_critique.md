# M2: AI critique of the architecture

The defense asks for an AI critique of your architecture and 2–3 of its points accepted or
refuted with arguments. Run it yourself, in a fresh chat with any assistant, after the AWS
deployment works, so it critiques what you actually built. Paste the transcript below
unchanged.

## Prompt used

```
You are reviewing the architecture of a student project: a light DynamoDB-like key-value
store, milestone 2 of 5 (sharding; replication comes in M3, failure handling in M4,
autoscaling and rebalancing in M5). Constraints: AWS Academy Learner Lab (no IAM role
creation, temporary credentials, $50 budget for all milestones), private subnets without NAT.

Attached: proposal.md, design.md, ADRs 0004-0008, iac/app.yaml.

Critique the design as a senior distributed-systems engineer. For each point give: the
problem, a concrete failure scenario, its severity for M2 specifically, and what you would
change. Do not list problems that the proposal already declares out of scope for M2 unless
the design makes them harder to fix later.
```

Attach: `openspec/changes/setup-m2-sharding/proposal.md`, `design.md`, `docs/adr/0004`–`0008`, `iac/app.yaml`.

## Transcript

TODO: paste.

## Points accepted or refuted

For each point: what the AI said (one sentence), accept or refute, the argument, and what
changed in the code or ADRs if accepted (commit link).

1. TODO
2. TODO
3. TODO
