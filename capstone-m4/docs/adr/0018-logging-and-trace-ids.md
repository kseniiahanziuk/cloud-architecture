# ADR 0018: Structured logs and trace IDs

## Context

M4 asks for structured logging with trace IDs to follow a request through the system. In M3 the nodes log plain text lines to journald, and `report-status.sh` uploads the last 300 journal lines of every node to S3 every 30 s (the private nodes have no SSH and no Session Manager). A read touches three processes (the coordinator and two replicas), a write two, so a problem in one request is spread over several logs. Limits: no route from the private subnets to CloudWatch Logs (ADR 0016), standard library only, and the benchmark runs about 900 requests per second through the coordinator.

## Options considered

**Where trace IDs come from**

- *W3C `traceparent` and OpenTelemetry:* the standard, with spans and parent IDs, but it needs the OpenTelemetry SDK or a careful reimplementation, and a collector to send spans to. Rejected for M4.
- *One `X-Trace-Id` header (chosen):* taken from the request if valid (1 to 64 of `A-Za-z0-9._:-`), otherwise a new random 16-hex-digit ID; returned in the answer; passed on by the coordinator to every replica it calls.

**What is logged**

- *Every request on every node, to journald:* at 900 requests per second plus two replica calls per read, journald on a `t3.micro` would take a visible share of the CPU, and the 300 lines uploaded to S3 would cover a fraction of a second. Rejected.
- *Sampling:* fewer lines, but the request someone asks about is usually the one that was not sampled. Rejected.
- *Every request and call to a rotating file, only slow or failed ones to journald (chosen).*

**Where the logs go**

- *CloudWatch Logs:* needs the agent and a route out. Rejected (ADR 0016).
- *S3, as today, with more lines, compressed (chosen):* the last 20 000 lines of each node's JSON log, gzipped, as `status/<node>.jsonl.gz` every 30 s.

## Decision

- Every log line is one JSON object: `ts` (UTC, milliseconds), `level`, `logger`, `role`, `node`, `shard`, `replica`, `trace_id` when there is one, `msg`, plus fields of the event.
- Each served request writes a line with `kind: request`, method, path, operation, status, duration in ms, start time in microseconds, client address, and `agent`/`table` for agent requests (logger `kvstore.access`). Each call to another node writes `kind: call` with the target replica, path, status (0 = no answer) and duration (logger `kvstore.calls`). Polling endpoints (`/health`, `/metrics`, heartbeats, the replication long poll) are not logged.
- The lines go to `/var/lib/kvstore/logs/node.jsonl` (20 MB, three rotated files). The console (journald) gets everything except request and call lines, which it gets only when the status is 5xx, there was no answer, or they took 300 ms or more.
- `report-status.sh` uploads the last 20 000 lines every 30 s. `scripts/trace.py <trace-id>` (CloudShell) downloads them, keeps the lines with that ID and prints them as a timeline in order of start time; `--slowest N` and `--errors N` list coordinator requests to start from.
- The quorum read pool and the metrics pool get the trace ID explicitly (`obs.with_trace`), because thread-local values do not cross into pool threads.
- Never logged: the agent key, record attributes, request bodies.

## Consequences

- A request can be followed from the client to each replica with one ID, also one the client chose (`curl -H 'X-Trace-Id: demo-1'`), which makes a demo reproducible.
- It is a log correlation, not tracing with spans: there are no parent-child links, and the timeline's offsets between nodes depend on their clocks (NTP, typically within milliseconds).
- Logs reach S3 up to 30 s late and only the newest 20 000 lines per node are there: at benchmark load that is a few seconds of coordinator traffic, at demo load hours. An older trace has to be read from the node's file, which on a private node means waiting for the next upload or adding an upload of a rotated file. This is the main gap for investigating a real incident.
- Writing every line to a file costs CPU on the coordinator under load; the M5 benchmark will show how much, against M3.
- Metrics (ADR 0013) and logs share the operation names, so a bad minute on the dashboard leads to `trace.py --slowest` or `--errors` for the same time.

## Where it lives

- `capstone-m4/app/kvstore/obs.py`: trace ID helpers, `JsonFormatter`, `ConsoleFilter`, `setup_logging`
- `capstone-m4/app/kvstore/httpserver.py` (`_handle`, `_access`), `client.py` (header and `kvstore.calls` lines), `quorum.py`
- `capstone-m4/deploy/install.sh` (`--log-file`), `report-status.sh` (upload)
- `capstone-m4/scripts/trace.py`

## To verify

- `tests/test_m4.py`: `TraceIds`, `TracingAcrossNodes`
- On AWS: a read with `X-Trace-Id`, then `trace.py` in CloudShell shows the coordinator, its two calls and the two replicas' lines (`docs/m4/aws_checks.md`, check 5)
