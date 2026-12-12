## 1. Decisions (before any code)

- [x] 1.1 ADR 0013: which metrics, why those, which are SLIs
- [x] 1.2 ADR 0014: SLO values and alarms
- [x] 1.3 ADR 0015: agent boundaries and authorisation
- [x] 1.4 ADR 0016: where monitoring runs, how metrics leave the private subnets
- [x] 1.5 ADR 0017: record versions and Last-Write-Wins
- [x] 1.6 ADR 0018: structured logs and trace IDs
- [x] 1.7 `api/openapi.yaml`: `X-Trace-Id`, `X-Kv-Timestamp`, `X-Kv-Conflict`, `X-Agent-Key`, `/metrics`, `/cluster/metrics`, new error codes

## 2. Observability in the nodes

- [x] 2.1 `obs.py`: trace ID context, JSON formatter, console filter, `Metrics`, histograms, `delta`, `percentile`
- [x] 2.2 `httpserver.py`: operation names on routes, trace ID in and out, timing, access lines; `client.py`: trace header and call lines
- [x] 2.3 `coordinator.py`: `/metrics`, `/cluster/metrics`, requests per shard; `replica.py`: `/metrics`, follower lag in seconds
- [x] 2.4 `monitor.py` and `python3 -m kvstore monitor` (with `--dry-run`)
- [x] 2.5 `scripts/trace.py` (S3 and local directory; `--slowest`, `--errors`)
- [x] 2.6 Tests: `Percentiles`, `Deltas`, `TraceIds`, `TracingAcrossNodes`, `ClusterMetrics`

## 3. Conflict resolution

- [x] 3.1 `storage.py`: `HLC`, timestamps in entries and cells, LWW in `plan_write`, tombstones with timestamps
- [x] 3.2 Leader HLC restored from the log; coordinator `X-Kv-Timestamp` in and out, `X-Kv-Conflict: lost`
- [x] 3.3 `kvctl.py lww`
- [x] 3.4 Tests: `HybridLogicalClock`, `LastWriteWins`, `LwwOverHttp`

## 4. Agent access

- [x] 4.1 `agent.py`: key check, operations, tables, create-only, size; wired as `Router.before`
- [x] 4.2 `gateway.py` and `python3 -m kvstore gateway`
- [x] 4.3 `mcp/kvstore_mcp.py`, `mcp/selftest.py`, `mcp/claude_desktop_config.example.json`
- [x] 4.4 Tests: `AgentAccess`, `AgentGateway`, `McpProtocol`, `McpAgainstGateway`

## 5. Infrastructure and delivery

- [x] 5.1 `iac/app.yaml`: parameters, SNS topic, 14 alarms, dashboard, `BenchFromAgents`, outputs; instances and launch template unchanged
- [x] 5.2 `deploy/install.sh`: agent configuration, log file, monitor and gateway units; `report-status.sh`: JSON log upload, monitor state
- [x] 5.3 `scripts/deploy.sh`: agent key, in-place upgrade from M3, alarm muting, `ALERT_EMAIL`, `AGENT_CIDR`
- [x] 5.4 `scripts/run_local.sh`: gateway, monitor (dry run), log files
- [x] 5.5 `.github/workflows/m4-pipeline.yml`; `m3-pipeline.yml` no longer deploys
- [ ] 5.6 `cfn-lint` clean in CloudShell; green `test` job on the `lab-4` pull request (screenshot)

## 6. Checks on AWS (evidence in `docs/m4/aws_checks.md`)

- [x] 6.1 Permissions: policy simulator for `PutMetricData`, `PutMetricAlarm`, `PutDashboard`, SNS, SSM
- [x] 6.2 In-place upgrade from M3: no instance replaced (M3 data not shown: the M3 stack in this session was empty)
- [x] 6.3 Metrics in CloudWatch, dashboard with data, 14 alarms `OK`, e-mail subscription confirmed
- [x] 6.4 A trace followed through the coordinator and two replicas
- [x] 6.5 Follower down: node-down alarm and e-mail; back: OK e-mail; lag visible on the dashboard
- [x] 6.6 Coordinator down: its alarm fires; detection time recorded
- [x] 6.7 LWW demo
- [x] 6.8 High latency or error rate alarm fired on purpose
- [x] 6.9 Claude Desktop with the MCP server: four tools; create, read, delete; refused table; no update

## 7. Deliverables

- [x] 7.1 Root `README.md`: M4 section (bring up, verify, what changed)
- [x] 7.2 `docs/m4/aws_guide_uk.md`, `docs/m4/runbook.md`, `docs/m4/mcp.md`, `docs/m4/control_questions.md`
- [ ] 7.3 `docs/m4/ai_critique.md`: transcript and 2–3 points accepted or refuted
