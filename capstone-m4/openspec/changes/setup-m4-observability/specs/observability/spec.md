## ADDED Requirements

### Requirement: Request metrics on every node
Every node SHALL count the requests it serves by operation and HTTP status, keep a latency histogram per operation, and return both, cumulative since start and with an instance ID that changes on restart, at `GET /metrics`.

#### Scenario: Counters grow with requests
- **WHEN** a client writes and reads one item through the coordinator
- **THEN** the coordinator's `/metrics` shows one more `put` and one more `get` with their statuses, and the leader's shows one more `replica_put`

### Requirement: Cluster metrics in one answer
The coordinator SHALL answer `GET /cluster/metrics` with its own metrics, the `/metrics` of every registered replica, and per shard the replicas up, the leader, the record count, the requests routed and each follower's lag in entries and seconds. A replica that does not answer within 2 s SHALL be reported with `up: false`.

#### Scenario: Follower stopped
- **WHEN** a follower is stopped and its leader appends a write
- **THEN** `/cluster/metrics` shows that follower `up: false`, the shard `replicas_up: 2`, and the follower's lag in seconds above 0

### Requirement: Publishing to CloudWatch
A monitor on the bench host SHALL read `/cluster/metrics` every 60 s and publish per-minute values to CloudWatch namespace `CapstoneKV`: request and 5xx counts and p50/p95/p99 for coordinator reads and writes, `NodeUp` for 7 nodes, request count and p99 per replica, lag in seconds per follower, records, routed requests and replicas up per shard. When the coordinator does not answer it SHALL publish only `NodeUp{coordinator} = 0`.

#### Scenario: Restarted node
- **WHEN** a node restarts between two monitor cycles
- **THEN** the next values for it count from the new process's start and are never negative

### Requirement: Dashboard and alarms
The application stack SHALL contain a dashboard showing cluster health, coordinator latency percentiles with SLO lines, throughput, errors and error rate, replication lag, load per replica and the distribution of records and requests over shards, and SHALL contain alarms that send e-mail through SNS on ALARM and OK.

#### Scenario: Node down
- **WHEN** a replica instance is stopped
- **THEN** `capstone-node-down-<replica>` goes to ALARM within about 3 minutes and an e-mail is sent; after the start it returns to OK

#### Scenario: Coordinator or monitor stops
- **WHEN** the coordinator or the bench host stops
- **THEN** `capstone-node-down-coordinator` goes to ALARM, because missing values count as 0

#### Scenario: Latency SLO broken
- **WHEN** the coordinator's read p99 stays above the threshold (100 ms by default) for 3 minutes
- **THEN** `capstone-read-p99` goes to ALARM

### Requirement: Structured logs with trace IDs
Every node SHALL write JSON log lines with role, node, shard, replica and the current trace ID. The HTTP server SHALL take `X-Trace-Id` from a request when it is valid, otherwise create one, return it in the answer, and the node-to-node client SHALL send it on. Every served request and every node call SHALL be written to the node's log file; to journald only when failed or slow.

#### Scenario: Following a read
- **WHEN** a client reads an item with `X-Trace-Id: demo-1`
- **THEN** the answer has `X-Trace-Id: demo-1`, and the logs contain the coordinator's request line, its two calls and both replicas' request lines with `trace_id: demo-1`, which `scripts/trace.py demo-1` prints as a timeline

#### Scenario: Invalid trace ID
- **WHEN** a request carries `X-Trace-Id` with a space in it
- **THEN** the answer carries a newly generated trace ID instead
