# ADR 0014: SLO values and the alarms that watch them

## Context

M4 asks for an SLO for the store and alerts for a node down, a p99 above a threshold and replication lag above N seconds. The numbers must come from somewhere we can point to. What we have:

- **M3 benchmark** (`capstone-m3/bench/results.md`, YCSB workload A, 100 000 records, 200 000 operations, 8 threads, 2026-12-10): 920 ops/s; READ p99 25.6 ms, UPDATE p99 35.5 ms, INSERT p99 26.2 ms. The coordinator was the busiest node and ran out of CPU credits during one of the runs (`t3.micro` in `standard` credit mode drops to about 10 % of a vCPU then).
- **M2 baseline**: READ p99 12.1 ms, UPDATE p99 12.5 ms at 1 520 ops/s, without replication.
- **Timeouts in the code**: a write waits at most 1 s for the follower acknowledgement (ADR 0009), a node call times out after 3 s, a replica heartbeats every 5 s and counts as stale after 15 s.
- **The lab itself**: sessions of up to 4 hours, instances stopped between sessions. A 30-day window is mostly time when the store is not running.

## Options considered

**Latency**

- *The benchmark p99 itself (about 26 ms reads, 36 ms writes):* this is the p99 at a load close to saturation on a coordinator with CPU credits. Any burst or credit exhaustion breaks it. Rejected as a target.
- *A round number with headroom of about 4× the measured p99 (chosen):* read p99 ≤ 100 ms, write p99 ≤ 150 ms. Writes get more because they wait for an fsync on two machines and a network round trip in between (ADR 0011).
- *Seconds (anything below the 1 s acknowledgement timeout):* would never alarm before clients see failures. Rejected.

**Availability**

- *99.9 %:* an error budget of 43 minutes per 30 days. In M3 a single follower restart cost a few `503`s and a leader stop makes every write of its shard fail until the leader is back (no failover). A lab with nightly stops and a test that stops leaders on purpose would spend that budget in one session. Rejected.
- *99.5 % of item requests without a 5xx (chosen):* an error budget of 0.5 % of requests.
- *Time-based (minutes up):* needs a probe; the request-based ratio comes from counters we already have.

**Replication lag**

- *1 s:* the acknowledgement timeout. A follower behind by more than that already makes writes fail if the other follower is down too. But one slow fsync on a `t3.micro` can pass 1 s and would page someone for nothing. Rejected.
- *5 s (chosen):* five times the acknowledgement timeout, equal to the follower's long-poll wait. In normal operation the lag is one round trip (milliseconds).

**Node down**

- *Alarm on the first minute without a heartbeat:* a reboot during a deploy or a slow start would page every time. Rejected (deploys also mute alarms, see below).
- *Two consecutive minutes with NodeUp = 0 (chosen).*

## Decision

| SLO | SLI (ADR 0013) | Alarm |
|---|---|---|
| 99.5 % of item requests answered without 5xx | `ErrorCount / RequestCount`, coordinator, read + write | `capstone-availability`: more than 1 % in two consecutive 5-minute windows |
| read p99 ≤ 100 ms | `LatencyP99` Node=coordinator Op=read | `capstone-read-p99`: above 100 ms for 3 consecutive minutes |
| write p99 ≤ 150 ms | `LatencyP99` Node=coordinator Op=write | `capstone-write-p99`: above 150 ms for 3 consecutive minutes |
| follower lag ≤ 5 s | `ReplicationLagSeconds` per follower | `capstone-replication-lag-<follower>`: above 5 s for 2 consecutive minutes |
| a node down is noticed within about 3 minutes | `NodeUp` per node | `capstone-node-down-<node>`: below 1 for 2 consecutive minutes |

The thresholds are stack parameters (`ReadP99ThresholdMs`, `WriteP99ThresholdMs`, `LagThresholdSeconds`, `ErrorRateThresholdPercent`), so they can be changed without code. Every alarm sends an e-mail through the SNS topic `capstone-alerts` when it goes to ALARM and when it returns to OK. `deploy.sh` turns alarm actions off while it restarts nodes and on again 150 s after the rollout.

The availability alarm is a simplified burn-rate alert: 1 % errors is twice the rate the budget allows, held for 10 minutes. A short burst (one leader restart) does not page; a shard that stays down does.

**Detection time for a node down**, worst case, from the stop to the e-mail: a replica is `stale` 15 s after its last heartbeat (3 × 5 s), and a stopped one stops answering `/metrics` at once; the monitor publishes at most 60 s later; the alarm needs 2 data points of 60 s; CloudWatch evaluates once a minute. That is roughly 2 to 3.5 minutes. The coordinator stops sending reads to a replica that failed for 5 s right away (ADR 0009), so clients are affected for one request, not for those minutes. The coordinator's own alarm turns a missing value into 0 (`FILL(m, 0)`), so it fires in the same time when the coordinator, or the monitor, stops.

## Consequences

- The latency thresholds sit far above normal values; they catch a coordinator that ran out of CPU credits or a replica that stalls, not a 20 % regression. The benchmark comparison in M5 is where small regressions are seen.
- The SLO window is the time the lab runs, not 30 calendar days; with sessions of a few hours, the budget is a few hundred failed requests per session at the load of a demo.
- A p99 over a minute with few requests is close to the slowest single request; the 3-minute rule avoids paging on one slow request at night. With no requests there is no p99 and the alarm treats the gap as OK (`notBreaching`).
- The lag alarm does not see a follower that is down while nobody writes (lag stays 0); the node-down alarm does.
- The numbers are a first guess backed by M3 measurements. The checks on AWS (`docs/m4/aws_checks.md`) record how close normal operation comes to them; if normal traffic gets near a threshold, the threshold changes and this ADR gets a follow-up.

## Where it lives

- `capstone-m4/iac/app.yaml`: parameters, `AlertTopic`, the 14 `Alarm*` resources, the SLO line on the dashboard
- `capstone-m4/scripts/deploy.sh`: `alarms_mute`, `alarms_unmute`
- `capstone-m4/docs/m4/runbook.md`: what to do when each alarm fires
