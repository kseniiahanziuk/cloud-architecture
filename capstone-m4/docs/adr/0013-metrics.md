# ADR 0013: Which metrics we collect, and why those

## Context

M4 asks for latency (p50, p95, p99), throughput and error rate for the coordinator and the shards, a dashboard with cluster health, replication lag and shard distribution, and alerts for a node down, high p99 and replication lag. Three limits shape the choice:

- **Cost.** CloudWatch bills custom metrics per metric per month, and every distinct combination of dimensions is a separate metric. The pricing page gives $0.30 per metric-month for the first 10 000 metrics, prorated by the hour; alarms are billed per metric they evaluate (pricing page, December 2026; check it again before putting the number in a budget). The course budget for M2 to M5 is $50 (`capstone-m1/quotas_and_budget.md`). A per-operation, per-status, per-node breakdown of every metric would be a few hundred metrics, more than the whole budget per month.
- **Where the numbers come from.** The nodes have no metrics library (standard library only, ADR 0007) and no route to CloudWatch (ADR 0016), so every metric is counted in our own code and sent by the monitor once a minute.
- **What a defence must show.** Every SLO in ADR 0014 needs one metric that measures it (an SLI), and every alarm needs one metric to watch.

## Options considered

- **Everything, per node and operation:** request count, error count and p50/p95/p99 for each of about 12 operations on 7 nodes. Around 400 metrics, $120 a month if they ran all month. Rejected.
- **Only what alarms need:** NodeUp, coordinator p99, lag. Cheapest, but the dashboard could not show throughput, the error rate or how load and data are spread over the shards, which the task asks for. Rejected.
- **SLIs at the coordinator, health and load per replica, distribution per shard (chosen).** About 40 metrics.

## Decision

Every node counts each request it serves by operation and HTTP status, and keeps a latency histogram per operation (22 fixed buckets from 1 ms to 5 s plus an open one), cumulative since start (`app/kvstore/obs.py`, `GET /metrics`). The monitor takes the difference between two snapshots a minute apart and publishes, in namespace `CapstoneKV`:

| Metric | Dimensions | Count | Why |
|---|---|---|---|
| `RequestCount`, `ErrorCount` (5xx) | Node=coordinator, Op=read/write | 4 | throughput and the availability SLI |
| `LatencyP50`, `LatencyP95`, `LatencyP99` | Node=coordinator, Op=read/write | 6 | the latency SLIs (p99), and the shape of the distribution (p50, p95) |
| `NodeUp` | Node=coordinator and each of 6 replicas | 7 | node-down alarms, cluster health |
| `RequestCount`, `LatencyP99` | Node=<replica>, Op=replica | 12 | load per replica (are reads spread, ADR 0009?) and which replica is slow |
| `ReplicationLagSeconds` | Replica=<follower> | 4 | the lag SLI and alarm |
| `ShardItems`, `ShardRequests`, `ReplicasUp` | Shard | 6 | shard distribution (data and load) and whether each shard still has a quorum |

That is 39 metrics. `read` groups GET, HEAD and partition queries of items; `write` groups PUT, PATCH and DELETE. Table and cluster endpoints, `/health` and `/metrics` are counted on the node but not published.

**SLIs are the coordinator's numbers**, because the coordinator sees every client request from start to end, including the quorum wait and retries; a replica's p99 says nothing about what a client waited. The SLIs are: read p99, write p99, the share of item requests without a 5xx, follower lag in seconds. The other metrics are for diagnosis: they explain an SLI that went bad (which replica is slow, which shard has the load, which node is down). A 4xx is not counted as an error: `404` for a missing item or `409` for an existing one is a correct answer.

**Percentiles are computed by the monitor from the histogram counts of the minute**, by linear interpolation inside the bucket. With fewer than 100 requests in a minute, p99 is close to the slowest request. The open bucket (over 5 s) reports 5 000 ms.

**Replication lag is in seconds, measured on the leader**: the age of the oldest log entry a follower has not confirmed yet (the leader remembers when it appended each entry). With no writes the lag is 0 even if a follower is down; the node-down alarm covers that case.

## Consequences

- About 39 metrics: about $12 a month if published 24/7, less in practice because metrics are billed only for the hours they get data. 14 alarms evaluate 17 metrics (the availability alarm uses four). The dashboard references fewer than 50 metrics.
- Percentiles are approximate: the error is at most the width of the bucket (for example 50 to 75 ms). Good enough for a 100 ms SLO; not good enough to compare 1.2 ms with 1.4 ms.
- Percentiles cannot be combined across minutes or nodes in CloudWatch (an average of p99s is not a p99). The alarms use the per-minute p99 directly. For a monthly p99 the raw histograms would have to be kept; they are not.
- Per-operation detail (PUT vs PATCH, GET vs HEAD) is only in `GET /metrics` on the node and in the logs, not in CloudWatch.
- No CPU, memory or disk metrics from inside the instances (that would need the CloudWatch agent and a route to CloudWatch). EC2's own 5-minute CPU and status-check metrics are free and are on the instance's Monitoring tab.

## Where it lives

- `capstone-m4/app/kvstore/obs.py`: `Metrics`, `Histogram`, `delta`, `percentile`
- `capstone-m4/app/kvstore/httpserver.py`: every request timed and counted with its route's operation name
- `capstone-m4/app/kvstore/coordinator.py`: `GET /metrics`, `GET /cluster/metrics`, requests per shard
- `capstone-m4/app/kvstore/replica.py`: `GET /metrics`, `lag_seconds`
- `capstone-m4/app/kvstore/monitor.py`: the list above, as code
- `capstone-m4/iac/app.yaml`: dashboard and alarms

## To verify

- `tests/test_m4.py`: `Percentiles`, `Deltas`, `ClusterMetrics.test_monitor_data_and_lag_in_seconds`
- On AWS: CloudWatch → Metrics → All metrics → `CapstoneKV` shows the dimension groups above; the dashboard `capstone-kvstore` has data in every widget after a `kvctl.py fill`.
