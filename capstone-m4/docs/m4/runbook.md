# M4 runbook: what to do when an alarm fires

Every alarm e-mail names the alarm. Start from the section with that name. Commands marked **[Bench]** run in Session Manager on `capstone-bench` after the setup lines below; **[CloudShell]** commands run from the unpacked repository (`~/m4`).

**[Bench]** setup, once per session:

```bash
sudo -i
. /etc/profile.d/kvstore.sh
K="python3 /opt/kvstore/current/scripts/kvctl.py"; C=$KV_COORDINATOR_URL
```

First look, for every alarm:

1. Dashboard `capstone-kvstore` (CloudWatch → Dashboards): which widget changed, and when.
2. **[Bench]** `$K status` and `$K metrics`: which replica is `stale` or `NO`, which follower is behind.
3. **[CloudShell]** `python3 capstone-m4/scripts/trace.py --errors 20` or `--slowest 20`: the failing or slow requests, with trace IDs; then `trace.py <id>` for one of them.
4. S3 → `capstone-artifacts-<account>` → `status/<node>.log`: the node's last journal lines (start-up errors, `refusing to start`, tracebacks).

## node-down

`capstone-node-down-<replica>`: the coordinator has had no heartbeat from the replica for 15 s, or the replica did not answer `/metrics`, for 2 minutes in a row.

| What you see | Meaning | Action |
|---|---|---|
| EC2: instance `stopped` | stopped by hand or by the lab | Start it. A follower catches up from its leader and registers again; a leader takes writes again as soon as it is back. |
| EC2: `running`, status checks failing | instance problem | Reboot it from the console. If the checks keep failing, the volume may be damaged: see M3 `design.md`, "Lost disks". |
| EC2 fine, `status/<node>.log` shows `refusing to start` | the replication log is damaged or the arguments are wrong | Do not delete the log. Copy the error into the incident notes; a damaged follower log can be moved away so the follower copies everything again (M3 design). |
| `$K status` shows the follower with `ERROR log mismatch` | the leader lost its disk and started a new history | Writes of that shard stop being confirmed. Manual procedure, M3 `design.md`, "Lost disks". |

Impact on clients: one follower down changes nothing (R = W = 2 of 3). A leader down: writes of its shard get `503`, reads still work. Two replicas of a shard down: that shard refuses reads and writes.

`capstone-node-down-coordinator`: no `NodeUp = 1` for the coordinator for 2 minutes. Either the coordinator is down, or the monitor on the bench host stopped publishing (bench stopped, `kvstore-monitor` failing, credentials of `LabRole` refused).

1. EC2: is `capstone-coordinator` running? Is `capstone-bench` running?
2. S3 → `status/bench.json` → field `monitor`: `published_at` (epoch seconds) and `failed_chunks`. Old `published_at` means the monitor is the problem.
3. **[Bench]** `systemctl status kvstore-monitor --no-pager; journalctl -u kvstore-monitor -n 30 --no-pager`
4. **[Bench]** `curl -s $C/health | head -c 300`: if this answers, the coordinator is fine and the monitor is the problem.

While the coordinator is down, nothing else is reported: the replica alarms go to INSUFFICIENT_DATA after a few minutes (no e-mail) and return to OK once the coordinator is back.

## high-latency

`capstone-read-p99` / `capstone-write-p99`: the coordinator's p99 was above the threshold for 3 minutes.

1. Dashboard: is the throughput higher than usual (load), or is the same load slower (a sick node)?
2. Dashboard "Replica p99": one replica much slower than the others points to that replica.
3. EC2 → the coordinator and that replica → Monitoring → **CPU credit balance**. At 0 a `t3.micro` runs at about 10 % of a vCPU; latency rises for everything on it.
4. **[CloudShell]** `trace.py --slowest 10`, then `trace.py <id>`: which call inside the request took the time (the coordinator's own work, the leader, a follower, the hedged read).
5. Writes slow, reads fine: the leader or both followers are slow (fsync, CPU). A follower down does not slow writes; both slow does.

Mitigation in M4 is manual: wait for credits, stop the load, or reboot a stuck node. Autoscaling on p99 is M5.

## replication-lag

`capstone-replication-lag-<follower>`: the follower has not confirmed an entry that its leader appended more than 5 s ago, for 2 minutes.

1. **[Bench]** `$K status`: is the follower `up`? Its notes show `ERROR ...` if it cannot fetch from the leader.
2. Follower down: see node-down; the lag alarm follows the node-down alarm when writes continue.
3. Follower up but behind: CPU credits on the follower (Monitoring), or it is catching up after a long stop (`received N since start` grows). It returns to OK once it has caught up.
4. Impact: none while the other follower is current. If both followers lag, writes start to fail with `503 WRITE_NOT_CONFIRMED`.

## errors

`capstone-availability`: more than 1 % of item requests got a 5xx in two 5-minute windows.

1. Dashboard "5xx answers per minute": reads, writes or both?
2. **[CloudShell]** `trace.py --errors 20`: the error codes (`WRITE_NOT_CONFIRMED`, `QUORUM_NOT_REACHED`, `REPLICA_UNAVAILABLE`, `NO_LEADER`, `INTERNAL`).
3. Map the code to the cause: `REPLICA_UNAVAILABLE` on writes = leader down; `WRITE_NOT_CONFIRMED` = both followers down or slow; `QUORUM_NOT_REACHED` = two replicas of a shard down; `INTERNAL` = a bug, the traceback is in `status/<node>.log`.
4. Fix the node (node-down section). Writes answered `503 WRITE_NOT_CONFIRMED` may still appear once the followers are back (M3 behaviour); tell the client to read before retrying.

## Lab sessions and deploys

- `deploy.sh` turns alarm actions off while it restarts nodes and on again 150 s after the rollout.
- At **End Lab** the lab stops every instance; all node-down alarms and the coordinator alarm will fire and e-mail. To avoid that: before End Lab, CloudWatch → Alarms → select all `capstone-*` → Actions → **Disable actions**; at the next session, after the nodes are up, **Enable actions**.
- With `BenchEnabled=false` there is no monitor, and the coordinator alarm stays in ALARM.
