# M3: AI critique of the architecture

The defense asks for an AI critique of your architecture and 2–3 of its points accepted or
refuted with arguments. Run it yourself, in a fresh chat with any assistant, after the AWS
checks work, so it critiques what you actually built. Paste the transcript below unchanged.

## Prompt used

```
You are reviewing the architecture of a student project: a light DynamoDB-like key-value
store, milestone 3 of 5 (replication; conflict resolution and failure handling come in M4,
autoscaling and rebalancing in M5). Constraints: AWS Academy Learner Lab (no IAM role
creation, temporary credentials, at most 9 instances, $50 budget for all milestones),
private subnets without NAT, Python standard library only on the nodes.

Attached: proposal.md, design.md, ADRs 0009-0012, iac/app.yaml, app/kvstore/replica.py,
quorum.py, replog.py.

Critique the design as a senior distributed-systems engineer. For each point give: the
problem, a concrete failure scenario with the sequence of events, its severity for M3
specifically, and what you would change. Check in particular the acknowledgement rule, the
quorum read, the log format and start-up, and the behaviour when replicas restart or lose
their disks. Do not list problems the proposal declares out of scope for M3 unless the
design makes them harder to fix later.
```

Attach: `openspec/changes/setup-m3-replication/proposal.md`, `design.md`, `docs/adr/0009`–`0012`,
`iac/app.yaml`, `app/kvstore/replica.py`, `quorum.py`, `replog.py`.

## Transcript

TODO: paste.

## Points accepted or refuted

For each point: what the AI said (one sentence), accept or refute, the argument, and what
changed in the code or ADRs if accepted.

1. TODO
2. TODO
3. TODO
