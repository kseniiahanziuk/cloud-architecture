# Design

## Context

See `proposal.md`. Decisions with their alternatives are in ADRs 0013 to 0018; this document shows how the pieces fit together and what happens on each path. Everything M3 decided (replica sets, log, quorums, placement, delivery) stays as it was unless a section below says otherwise.

## Goals / Non-Goals

**Goals**

- An operator learns by e-mail within about 3 minutes that a node is down, that p99 or the error rate broke its SLO, or that a follower fell behind.
- One dashboard shows cluster health, latency, throughput, errors, replication lag and how data and load are spread over the shards.
- Any request can be followed through the coordinator and the replicas by one trace ID.
- Writes from clients that send timestamps resolve by Last-Write-Wins regardless of arrival order.
- An AI agent in Claude Desktop can check, read, create and delete records in allowed tables, and nothing else.
- No instance replaced, no data lost on the upgrade from M3.

**Non-Goals**

- Automated incident response, backups, failover (proposal, Out of scope).

## Topology

```
 laptop: Claude Desktop ──stdio──► mcp/kvstore_mcp.py ──HTTP, X-Agent-Key──┐
                                                                           │ :8090, only from AgentCidr
 ┌──────────── VPC 10.20.0.0/16 (capstone-network, M1) ────────────────────┼───────────────────────┐
 │ public A   bench host (t3.small)                                         ▼                       │
 │              kvstore-gateway.service  :8090 ── forwards 5 kinds of request ──┐                   │
 │              kvstore-monitor.service  every 60 s: GET /cluster/metrics ──────┤                   │
 │                                         └── aws cloudwatch put-metric-data ──┼──► CloudWatch ────┼─► dashboard, 14 alarms ─► SNS ─► e-mail
 │                                                                              ▼ :8080             │
 │ private A  coordinator: checks X-Agent-Key (agent.json), /cluster/metrics asks replicas /metrics│
 │                                                                              │ :8081             │
 │ private A/B shard-a-1..3, shard-b-1..3 (as in M3) + /metrics, timestamps, JSON logs             │
 │                                                                                                 │
 │ every node, every 30 s: status/<node>.json, .log, .jsonl.gz ──S3 endpoint──► capstone-artifacts │
 └─────────────────────────────────────────────────────────────────────────────────────────────────┘
 CloudShell / pipeline: deploy.sh ─► SSM /capstone/agent-key (SecureString) ─► sha256 ─► s3://.../config/agent.json
```

## Request path with observability

1. The coordinator's HTTP server takes `X-Trace-Id` from the request or makes one, stores it in a thread-local, starts a timer.
2. The router matches the route; the route has an operation name (`get`, `put`, ...). The `before` hook (agent policy) runs for requests with `X-Agent-Key`.
3. The handler calls replicas. `ShardClient` adds `X-Trace-Id` to each call and writes a `kind: call` line with the target, status and duration. Quorum reads run in pool threads; the trace ID is handed over (`obs.with_trace`).
4. Each replica does the same as step 1 with the coordinator's trace ID, so its `kind: request` line has the same ID.
5. The answer carries `X-Trace-Id`. The coordinator counts the request in its `Metrics` (operation, status, duration) and writes its `kind: request` line.

Lines go to `/var/lib/kvstore/logs/node.jsonl`; journald gets only slow or failed request lines and all other log messages.

## Metrics path

```
node Metrics (cumulative) ──GET /metrics──► coordinator /cluster/metrics ──every 60 s──► monitor (bench)
   monitor: delta to previous snapshot per node (instance id detects restarts)
            → per-minute counts, p50/p95/p99 from histogram buckets, NodeUp, lag, shard values
            → aws cloudwatch put-metric-data (≤ 500 values per call)
            → /var/lib/kvstore/monitor.json → status/bench.json in S3
```

Replica `up` = the coordinator's registry state is `up` (heartbeat within 15 s) and `/metrics` answered within 2 s. Follower lag in seconds comes from the leader: for each follower position `p`, the time since the leader appended entry `p + 1` (0 if the follower has everything). The leader remembers append times of the last 200 000 entries; an older position counts from the leader's start.

## Write path with Last-Write-Wins

Under the leader's write lock (`storage.plan_write`):

```
stored = (item, version, ts) of the key
client_ts given?
  yes: > leader clock + 60 s → 400 TIMESTAMP_IN_FUTURE
       (client_ts, 0) <= stored.ts → LOST: answer {conflict: lost, winner}, nothing logged
       else ts = (client_ts, 0); HLC observes it
  no:  ts = HLC.now(); if ts <= stored.ts: ts = (stored.ts.ms, stored.ts.counter + 1)
entry {..., "ts": ts} → log (fsync) → apply → wait for W - 1 followers (M3)
```

Because a write enters the log only if its timestamp is newer, for one key the log order and the timestamp order are the same. Quorum reads keep merging by version (M3), which also keeps table drops working (ADR 0017).

## Agent path

```
Claude ─tools/call create_record─► kvstore_mcp.py ─PUT /tables/agent_notes/items/n1, X-Agent-Key, If-None-Match: *─►
gateway (bench :8090): key header present? body ≤ 16 KiB? rate ok? path one of 5 patterns? ─► coordinator :8080
coordinator: sha256(key) == agent.json key_sha256 ? op in {get, exists, put, delete, describe_table} ? table allowed ?
             agent PUT is always create-only → leader → 201 or 409 ITEM_EXISTS
```

## Deploy (in-place upgrade from M3)

1. Network and artifacts stacks (no changes). Release `releases/<v>/` with `mcp/` and `scripts/trace.py`.
2. Agent key: read `/capstone/agent-key` from SSM or create it; write `config/agent.json` (hash, tables) to S3.
3. `capstone-app` update: dashboard, alarms, topic, outputs; instances and launch template unchanged, so no replacement. The `Milestone` guard accepts `m3` and `m4`.
4. Alarm actions off; reboot nodes; each runs the M4 `install.sh` (coordinator: copies `agent.json`, adds `--agent-config`, `--log-file`; replicas: `--log-file`; bench: monitor and gateway units).
5. Wait for the rollout (as in M3). After 150 s, alarm actions on; also on failure (trap).

Replicas start from their M3 logs: entries without `ts` count as `[0, 0]`, the HLC starts at the highest `ts` in the log.

## Failure behaviour and what is observed

| Failure | Clients | Observed |
|---|---|---|
| A follower stops | nothing (R = W = 2 of 3) | `NodeUp` 0 for it, `ReplicasUp` 2, lag in seconds grows with writes; node-down alarm after 2 min, lag alarm if writes continue |
| A leader stops | writes of its shard `503`, reads work | node-down alarm; `ErrorCount` write grows; availability alarm if it stays down with write traffic |
| Both followers of a shard stop | writes `503 WRITE_NOT_CONFIRMED`, reads `503` | two node-down alarms, `ReplicasUp` 1, availability alarm |
| The coordinator stops | everything fails | no values from the monitor except `NodeUp{coordinator}=0`; coordinator alarm (FILL) after about 2 to 3 min (2.5 min measured); replica alarms go to INSUFFICIENT_DATA after a few minutes, no e-mail |
| The bench host or monitor stops | nothing | no values at all; coordinator alarm fires (missing = breaching), described in the runbook |
| Slow node (CPU credits out) | higher latency | p99 on the dashboard, p99 alarm after 3 minutes over the threshold; `trace.py --slowest` names the calls |

## Lost disks, M3 limits

Unchanged from M3: no failover, no automatic rebuild of a leader that lost its disk.

## Risks

- `t3.micro` CPU: writing every request to a log file adds work on the coordinator under the benchmark. Measured in M5.
- The gateway uses plain HTTP over the internet; mitigated by `AgentCidr` /32 and the narrow agent permissions (ADR 0015).
- One monitor on one host: if it dies, the coordinator alarm fires; the cause has to be read from `status/bench.json`.
