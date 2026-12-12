# M4: checks on AWS

Run on 2026-12-11 following `docs/m4/aws_guide_uk.md`. Times: terminal and CloudWatch in UTC, e-mail and console in UTC+2. Screenshots in `images/`, raw output in `command_outputs/`; the root `README.md` describes every screenshot.

## Deployment attempts

| Attempt | What happened | Fix |
|---|---|---|
| 1 | `deploy.sh m4-v1` over the M3 stack: agent key created in SSM, stack updated, 8 instances rebooted, `all nodes on m4-v1` at 18:07:34 UTC, alarm e-mails on again after 150 s | — (`command_outputs/deploy-m4-v1.txt`) |

## Checks

| # | Check | Expected | Result | Evidence |
|---|---|---|---|---|
| 1 | Permissions of `voclabs` and `LabRole` | the nine actions allowed | all `allowed` for both roles | `command_outputs/policy-simulator.txt`, `images/M4-01-policy-simulator.png` |
| 2 | In-place upgrade from M3 | no instance replaced; same instance IDs; `Milestone = m4` | change set: 16 × `Add`, no instance; same 8 IDs and launch times (17:13:42 UTC) before and after; `Milestone = m4`. M3 data not shown: the M3 stack in this session was new and empty (all replicas at version 0, `404: 300`) | `command_outputs/instances-before.txt`, `instances-after.txt`, `deploy-m4-v1.txt`, `status-after-upgrade.txt`, `check-after-upgrade.txt`; `images/M4-02a`, `M4-02b`, `M4-02c` |
| 3 | Monitoring resources | 14 alarms, dashboard, confirmed subscription, `config/agent.json`, monitor and gateway active | 14 alarms `OK`, actions enabled; subscription `Confirmed`; `agent.json` with hash and `agent_notes`; `kvstore-monitor` and `kvstore-gateway` active, monitor 0 failed chunks; coordinator `agent_access.enabled: true` | `command_outputs/alarms.txt`, `stack-outputs.txt`, `bench-services.txt`; `images/M4-03a` … `M4-03e` |
| 4 | Metrics and dashboard | data in every widget after traffic | every widget has data; 0 5xx; lag 0; 152 / 148 records, 1 824 / 1 776 routed requests on shard-a / shard-b | `command_outputs/kvctl-metrics.txt`; `images/M4-04-dashboard-1` … `-3` |
| 5 | Trace across nodes | read: coordinator, two calls, two replicas; write: coordinator, leader | read 5 lines on 3 nodes, 3.51 ms (replicas 0.2 ms each); write 3 lines on 2 nodes, 8.43 ms (leader 6.07 ms) | `command_outputs/trace-read.txt`, `trace-write.txt`, `trace-slowest.txt`, `trace-*-request.txt`; `images/M4-05-trace.png` |
| 6a | Follower down (shard-a-2) | node-down and lag alarms within about 3 min, OK after start | stop 21:07, both ALARM 21:09:59 (about 3 min); start 21:18, both OK 21:19:59; writes and reads kept working | `command_outputs/follower-down-status.txt`, `alarm-history.txt`; `images/M4-06a` … `M4-06e` |
| 6b | Coordinator down | coordinator alarm within about 3 min, OK after start | stop 21:22, ALARM 21:24:39 (about 2.5 min); start 21:33, OK 21:35:39. Replica node-down alarms went to INSUFFICIENT_DATA at 19:29 UTC (no e-mail) and back to OK at 19:35 UTC | `command_outputs/alarm-history.txt`; `images/M4-06f-coordinator-alarm.png`, `M4-06f-coordinator-alarm-email.png` |
| 7 | Last-Write-Wins | the older timestamp loses | writer A `200 X-Kv-Conflict lost`, read returns B (version 9 770) | `command_outputs/lww.txt`; `images/M4-07-lww.png` |
| 8 | Latency alarm on purpose | with `ReadP99ThresholdMs = 1`: ALARM and e-mail | ALARM 19:43:39 UTC on 4.98 / 8.06 / 17.5 ms; OK 19:45:20 UTC | `command_outputs/alarm-history.txt`; `images/M4-08a-latency-alarm.png` |
| 9 | MCP | self-test passes; Claude Desktop: four tools, create/read/delete, other table refused, no update, injection read as data | self-test `all checks passed`; first Claude attempt `STORE_UNREACHABLE` (gateway port not reachable from the laptop), then create and read (version 9 773), no update (explained, asked before deleting), `demo` refused from the tool schema, delete done, injection reported as data | `command_outputs/mcp-selftest.txt`; `images/M4-09a`, `M4-09c-*`, `M4-09d-*`, `M4-09f`, `M4-09g` |

## Notes

- Final state (`command_outputs/status-final/`, 20:11 UTC): all eight nodes on `m4-v1`, six replicas `up`, shard-a 10 033 × 3, shard-b 9 774 × 3.
- The gap in the dashboard at about 18:14 to 18:16 UTC is two minutes without monitor values.
