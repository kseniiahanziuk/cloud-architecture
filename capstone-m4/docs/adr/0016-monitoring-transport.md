# ADR 0016: Where monitoring runs and how metrics leave the private subnets

## Context

The coordinator and the six replicas are in private subnets whose only route out is the S3 gateway endpoint (ADR 0007). No NAT gateway, no interface endpoints. The bench host is in a public subnet with an Internet Gateway and runs `LabRole`, which may call `cloudwatch:PutMetricData` (to be confirmed with the policy simulator in `docs/m4/aws_checks.md`, check 1). Further limits:

- At most 9 instances; M3 uses 8.
- `t3.micro` nodes with 1 GiB of memory, Python standard library only.
- Changing the launch template (user data) replaces every instance and loses the replicas' logs (ADR 0012).
- The course budget; anything billed per hour keeps billing between lab sessions while it exists.

## Options considered

**Metrics backend**

- *Prometheus and Grafana on a new instance:* the 9th and last instance, installs from the internet, and the monitor of the cluster would itself need monitoring. Rejected.
- *Datadog or Sentry (free with the student pack):* an agent per node, which needs internet access from the private subnets, and an outside account and key. Rejected.
- *CloudWatch (chosen):* no server to run, dashboard and alarms are CloudFormation resources in the same stack, SNS sends the e-mails, and it keeps working when our instances stop, so it can notice that they stopped.

**How the numbers reach CloudWatch**

- *Interface VPC endpoint for `monitoring` in the private subnets:* each node could call PutMetricData itself. Billed per endpoint, per AZ, per hour, including between sessions (about $0.01 per AZ-hour, so about $15 a month for two AZs; check the PrivateLink pricing page). Rejected for cost.
- *NAT gateway:* about $33 a month plus data (M1 budget). Rejected for the same reason.
- *CloudWatch agent on every node:* needs one of the two routes above, and an install, which on these nodes means changing the launch template. Rejected.
- *Nodes write metric files to S3, something outside reads them:* S3 is reachable, but a Lambda to read and publish them is a new component with its own schedule. Rejected as more moving parts than needed.
- *The coordinator gathers, the bench host publishes (chosen):* the coordinator already reaches every replica on 8081 and the bench host already reaches the coordinator on 8080. One request per minute to `GET /cluster/metrics` returns the coordinator's counters, every replica's `/metrics` and the cluster view; a small process on the bench host turns that into CloudWatch values with the AWS CLI.

## Decision

- Every node serves `GET /metrics` (cumulative counters and histograms). The coordinator serves `GET /cluster/metrics`, asking the replicas in parallel with a 2 s timeout; a replica that does not answer is reported as down.
- `kvstore-monitor.service` on the bench host (`python3 -m kvstore monitor`, user `kvstore`) calls it every 60 s, computes per-minute values (ADR 0013) and sends them with `aws cloudwatch put-metric-data` (no SDK on the node). If the coordinator does not answer, it sends only `NodeUp{coordinator} = 0`. The last cycle's summary is written to `/var/lib/kvstore/monitor.json`, which `report-status.sh` puts into `status/bench.json` in S3.
- The coordinator alarm uses `FILL(m, 0)` and treats missing data as breaching, so a stopped monitor or a stopped bench host is reported like a stopped coordinator. Replica alarms treat missing data as `missing`: while the coordinator is down, only the coordinator alarm fires. The replica alarms keep their state for a few minutes and then go to INSUFFICIENT_DATA, which sends no e-mail (observed on AWS: after about 7 minutes, `docs/m4/aws_checks.md`, check 6b).
- Dashboard `capstone-kvstore`, the 14 alarms and the SNS topic `capstone-alerts` are resources of `capstone-app`. The instances and the launch template are unchanged; `install.sh` (part of the release) installs the monitor and the gateway on the bench host at the next boot.
- The namespace `CapstoneKV` is fixed in `install.sh` and is the default of the stack parameter `MetricNamespace`: the bootstrap reads only the M3 tags, and a new tag would need a new launch template.

## Consequences

- Nothing new billed per hour; CloudWatch bills the metrics, alarms and dashboard (ADR 0013).
- The bench host is now part of the monitoring. `BenchEnabled=false` turns monitoring off, and the coordinator alarm will then fire; this is written in the runbook.
- Replica metrics depend on the coordinator: when the coordinator is down, nobody reports the replicas. Accepted: without the coordinator the store does not serve clients anyway, and that alarm fires.
- One-minute resolution only. A spike shorter than a minute shows in the p99 of that minute but not when inside the minute it happened.
- If a node restarts between two scrapes, its counters start at zero again; the monitor sees the new instance ID and counts the new process from its start, so one minute can be overstated, never negative.
- No logs in CloudWatch Logs (that would need the same route out); logs go to S3 instead (ADR 0018).

## Where it lives

- `capstone-m4/app/kvstore/monitor.py`, `coordinator.py` (`cluster_metrics`)
- `capstone-m4/deploy/install.sh` (bench: `kvstore-monitor.service`), `report-status.sh`
- `capstone-m4/iac/app.yaml`: `Dashboard`, `Alarm*`, `AlertTopic`, `AlertSubscription`, outputs `DashboardUrl`, `AlarmNames`
- `capstone-m4/scripts/run_local.sh`: the monitor in `--dry-run` mode, printing what it would send
