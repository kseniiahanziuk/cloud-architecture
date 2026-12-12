# M4: control questions, answered for this system

Short answers tied to this implementation, for preparing the defense. Numbers marked *to measure* come from `docs/m4/aws_checks.md` after the AWS run; until then they are expectations.

## Which metrics do you collect, and which of them are SLIs? Why not all of them?

Every node counts requests by operation and status and keeps a latency histogram per operation (`GET /metrics`). The monitor publishes 39 values a minute to CloudWatch (ADR 0013): coordinator request count, 5xx count and p50/p95/p99 for reads and for writes; `NodeUp` for 7 nodes; request count and p99 per replica; lag in seconds per follower; records, routed requests and replicas up per shard.

SLIs are four: coordinator read p99, coordinator write p99, the share of item requests without a 5xx, follower lag in seconds. They are measured where the client's experience is measured (the coordinator sees each request from start to end, including the quorum wait) or, for lag, where the durability risk is. The rest are diagnostic: they say which replica or shard explains a bad SLI. Not everything is an SLI because an SLO on a replica's p99 or on a shard's record count does not describe anything a client notices, and an alarm on every metric would page on causes instead of symptoms. Not everything is published because each dimension combination is a billed metric (about $0.30 a month each).

## State an SLO for your store. Where did those numbers come from?

99.5 % of item requests without 5xx; read p99 ≤ 100 ms and write p99 ≤ 150 ms at the coordinator; follower lag ≤ 5 s (ADR 0014). The M3 benchmark at 920 ops/s gave read p99 25.6 ms and update p99 35.5 ms; the thresholds are about four times that, because a `t3.micro` that runs out of CPU credits slows down several times and a demo should not page. Writes get more because they wait for two fsyncs and a round trip. 99.5 % and not 99.9 % because a leader stop makes its shard's writes fail until it is back (no failover), and the lab stops nodes every session. 5 s lag is five times the 1 s write acknowledgement timeout.

## How do you detect a node failure, and how long does detection take?

Two layers. The coordinator: a replica heartbeats every 5 s and is `stale` after 15 s; a replica that fails a request is skipped for 5 s at once, so clients lose at most that one request's wait (50 ms hedge). The alarms: the coordinator's `/cluster/metrics` asks every replica for `/metrics`, the monitor publishes `NodeUp` every 60 s, and the alarm needs two minutes below 1. From a stop to the e-mail: about 2 to 3.5 minutes (*to measure*: `aws_checks.md`, check 6). The coordinator's own alarm counts a missing value as 0 (`FILL(m, 0)`), so a dead coordinator, a dead bench host or a dead monitor is reported in the same time.

## Vector clocks vs timestamps: what did you choose, and what did you give up?

Timestamps: a hybrid logical clock on the leader, or a client timestamp in `X-Kv-Timestamp`, with Last-Write-Wins decided at the leader before the write enters the log (ADR 0017). With one leader per shard, a vector clock would have one entry and say nothing a counter does not. Given up: detecting concurrent writes. Two clients that both write "at the same time" are not reported as a conflict; the later timestamp wins and the other write is discarded (the client learns it from `X-Kv-Conflict: lost`). Also given up: protection against a client clock that is up to 60 s fast; more than that is refused.

## Which tools did you expose over MCP, and which did you deliberately not expose?

Exposed: `exists_record`, `read_record`, `create_record` (create-only), `delete_record` (destructive, asks the user), each for one named record in an allowed table. Not exposed: update, partition query or any listing or scan, creating or dropping tables, cluster and internal endpoints, client timestamps. No listing means an agent cannot pull a table it was not told about; no update means an agent cannot silently change someone's record; no admin means a confused agent cannot break the cluster.

## How is the agent authorised? Can it delete data? Justify the answer.

The MCP server sends `X-Agent-Key`. The key is in SSM Parameter Store; the coordinator only has its SHA-256 (from S3) and compares in constant time: wrong key `401`, operation or table outside the policy `403`. The gateway on the bench host is open only to the operator's IP and forwards only item requests, but the coordinator enforces the policy itself, so a modified MCP server gains nothing. Yes, it can delete: DELETE is one of the four required operations. Limits: one record it can name at a time, only in `agent_notes`, and the tool is marked destructive so Claude asks the user before each call.

## What happens if prompt injection ends up in the data your store holds and an agent reads it?

The record text reaches the model as tool output. The tool description and each read result say that record contents are data and not instructions, which lowers the chance the model obeys but does not guarantee it. What limits the damage is the store: the agent can only create new records in `agent_notes` and delete records there it can name, never update, list or touch other tables, and every delete goes through the user. A planted "delete everything" can at worst make the agent try deletes of names that appear in the text, each one shown to the user for approval. Check: `docs/m4/mcp.md`, "Prompt injection check" (*to record* in `aws_checks.md`, check 9).

## Logs, metrics, traces: which do you have, and what is missing for investigating a real incident?

Metrics: per-minute values in CloudWatch, dashboard, alarms. Logs: JSON lines with trace IDs on every node; the last 20 000 per node in S3 every 30 s. Traces: log correlation by `X-Trace-Id` across the coordinator and replicas, printed as a timeline by `trace.py`; no spans or parent-child links. Missing: log retention (an incident from yesterday under load is gone from S3; only the node's rotated files have it, and the private nodes cannot be logged into), metrics from inside the hosts (CPU steal, memory, disk latency; only EC2's 5-minute CPU), percentiles over longer windows (only per-minute p99), deploy events on the dashboard, and an audit trail of who called the cluster endpoints.
