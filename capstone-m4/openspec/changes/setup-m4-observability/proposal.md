## Why

Milestone 3 left a replicated store that can only be watched by hand: `kvctl.py status` on the bench host and JSON status files in S3. Nothing tells the operator that a node stopped, that reads got slow or that a follower fell behind, and a failed request can only be looked for in the plain-text journal tails of seven nodes. Writes are ordered by arrival at the leader, so a client whose update arrives late overwrites a newer one. And there is no controlled way for an AI agent to use the store. Milestone 4 adds observability, conflict resolution and agent access.

Constraints carried over that shape this change:

- The private subnets reach only S3 (gateway endpoint): no NAT, no interface endpoints, no route to CloudWatch, SSM or the internet (ADR 0007).
- The launch template must not change: a new one replaces every instance, and a replaced replica loses its log (ADR 0012). M4 updates the M3 stack in place.
- At most 9 instances; M3 uses 8. Nothing new may need an instance.
- Python standard library only on the nodes; Python 3.9.
- Budget: $50 for M2 to M5. CloudWatch bills per metric, alarm and dashboard.

## What Changes

- **Metrics.** Every node counts its requests by operation and status and keeps latency histograms (`GET /metrics`). The coordinator answers `GET /cluster/metrics` with its own metrics, every replica's and the cluster view (replicas up, follower lag in seconds, records and requests per shard). A monitor process on the bench host publishes 39 per-minute values to CloudWatch (namespace `CapstoneKV`).
- **Dashboard and alerting.** A CloudWatch dashboard and 14 alarms (node down × 7, read and write p99, lag × 4, availability) in the application stack, with e-mail through SNS. `deploy.sh` mutes alarm actions while it restarts nodes.
- **SLOs.** 99.5 % of item requests without 5xx; coordinator read p99 ≤ 100 ms, write p99 ≤ 150 ms; follower lag ≤ 5 s; a node down noticed within about 3 minutes.
- **Logs and trace IDs.** JSON log lines on every node with role, shard, replica and trace ID; `X-Trace-Id` accepted, returned and passed to replicas; every request and node call in a rotating file; the newest lines uploaded to S3 every 30 s; `scripts/trace.py` prints one request as a timeline.
- **Versions and Last-Write-Wins.** Every record gets a timestamp from the leader's hybrid logical clock or from the client (`X-Kv-Timestamp`). The leader lets a write in only if its timestamp is newer than the stored copy's; a losing write is answered `200` with `X-Kv-Conflict: lost`. M3 data is kept (missing timestamp = 0).
- **Agent access.** An MCP server (one Python file, stdio) with four tools: exists, read, create (create-only) and delete. It calls an agent gateway on the bench host (port 8090, open only to `AgentCidr`), which forwards a narrow set of requests to the coordinator. The coordinator checks an agent key (SHA-256 from S3; the key in SSM Parameter Store) and limits agent requests to those operations on allowed tables.
- **Delivery.** `capstone-m4/` (copied from `capstone-m3/` and changed), `m4-pipeline.yml` with the M4 checks on a local cluster; `m3-pipeline` no longer deploys. The deploy updates the M3 stack in place.

## Out of scope

- Optional task 4 (automated incident response, backups, TTL cleanup, daily reports). Alarms send e-mail; the runbook says what to do.
- An alternative conflict strategy (custom merge, client-side resolution) and vector clocks (ADR 0017).
- Leader failover. A leader down still means writes of its shard fail until it is back; M4 makes that visible within minutes.
- CloudWatch Logs, distributed tracing with spans (OpenTelemetry), metrics from inside the instances (CPU, memory, disk) beyond EC2's own.
- Authentication for ordinary (non-agent) API calls, TLS.
- A remote (HTTP) MCP server and OAuth.

## Decisions required before implementation (ADRs)

Mandatory for M4:

- ADR 0013: which metrics are collected and why those
- ADR 0014: SLO values (and the alarms that watch them)
- ADR 0015: what an agent may do through MCP, and how it is authorised

Also needed before code, because they decide the structure:

- ADR 0016: where monitoring runs and how metrics leave the private subnets
- ADR 0017: record versions and Last-Write-Wins
- ADR 0018: structured logs and trace IDs

No implementation task starts until these six ADRs are written.

## Capabilities

### New Capabilities

- `observability`: metrics, dashboard, alarms, SLOs, structured logs, trace IDs.
- `conflict-resolution`: record timestamps and Last-Write-Wins.
- `mcp-agent-access`: MCP server, gateway, agent key and limits.

### Modified Capabilities

- `kv-api`: `X-Trace-Id`, `X-Kv-Timestamp`, `X-Kv-Conflict`, `X-Agent-Key`, `401`/`403` for agents, `GET /metrics`, `GET /cluster/metrics`.
- `app-infrastructure`: dashboard, alarms, SNS topic, gateway ingress rule, monitor and gateway services on the bench host; instances unchanged.
- `delivery-pipeline`: agent key and configuration, alarm muting, M4 checks in CI, in-place upgrade from M3.
- `shard-replication`, `shard-routing`, `benchmarking`, `network`: unchanged.

## Impact

- New: `capstone-m4/app/kvstore/obs.py`, `monitor.py`, `agent.py`, `gateway.py`; `capstone-m4/mcp/`; `scripts/trace.py`; `tests/test_m4.py`; ADRs 0013 to 0018 in `capstone-m4/docs/adr/`; `docs/m4/`; `.github/workflows/m4-pipeline.yml`.
- Changed in the copy: `httpserver.py`, `client.py`, `coordinator.py`, `replica.py`, `storage.py`, `quorum.py`, `__main__.py`, `iac/app.yaml`, `deploy/*.sh`, `scripts/deploy.sh`, `scripts/run_local.sh`, `scripts/kvctl.py`, `api/openapi.yaml`.
- `capstone-m3/` is not changed, except that `m3-pipeline.yml` no longer deploys.
- AWS: no new instance. New resources: 1 dashboard, 14 alarms, 1 SNS topic (and an e-mail subscription), 1 security group rule (only with `AgentCidr`), 1 SSM parameter. CloudWatch cost is in ADR 0013.
