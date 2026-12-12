# AI design review — Milestone 4

The defense requires an AI critique of the architecture and an argued accept/refute for 2–3 of its points. The review itself is not written yet: run the prompt below with a model of your choice, paste its answer unedited under "Review (model output)", then write your response.

## How the review was produced

- Model and interface: *(fill in)*
- Date: *(fill in)*
- Material given to the model: `openspec/changes/setup-m4-observability/proposal.md`, `design.md`, `docs/adr/0013`–`0018`, `iac/app.yaml`, `app/kvstore/obs.py`, `monitor.py`, `agent.py`, `gateway.py`, `storage.py`, `mcp/kvstore_mcp.py` *(adjust to what you actually attached)*

Prompt:

```
You are reviewing the architecture of a student project: a light DynamoDB-like key-value
store, milestone 4 of 5 (monitoring, conflict resolution, failure handling, agent access
over MCP; autoscaling and rebalancing come in M5). M3 built leader-based replication with
N=3, W=2, R=2. Constraints: AWS Academy Learner Lab (no IAM role creation, temporary
credentials, at most 9 instances, $50 budget for all milestones), private subnets that reach
only S3 (no NAT, no interface endpoints), Python standard library only on the nodes, the
launch template must not change (it would replace the instances and lose the replicas' logs).

Attached: proposal.md, design.md, ADRs 0013-0018, iac/app.yaml, app/kvstore/obs.py,
monitor.py, agent.py, gateway.py, storage.py, mcp/kvstore_mcp.py.

Critique the design as a senior SRE and security engineer. For each point give: the problem,
a concrete failure or attack scenario with the sequence of events, its severity for M4
specifically, and what you would change. Check in particular: whether the SLIs and alarm
rules would page on the failures that matter and stay quiet otherwise; the detection time
claims; the monitor as a single point of failure; the Last-Write-Wins rule and its edge
cases (clock skew, tombstones, table drops, M3 entries without timestamps); the agent
authorisation, the gateway on a public address, and prompt injection; what is missing to
investigate a real incident. Do not list problems the proposal declares out of scope for M4
unless the design makes them harder to fix later.
```

## Review (model output)

*(paste here)*

## Points and my response

Pick 2–3 points. For each: the point in one sentence, accept or refute, the argument (with a file, a test or a measurement), and what changed in the code or the docs if accepted.

### 1.

### 2.

### 3.
