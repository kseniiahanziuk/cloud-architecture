# M3: checks on AWS

How to run each check, step by step: `docs/m3/aws_guide_uk.md` (the check numbers below are the same).
Fill in the result and the evidence after the run; keep raw output in `command_outputs/` and
screenshots in `images/`. Nothing below is filled in until the checks have been run.

| # | Check | Expected | Result | Evidence |
|---|---|---|---|---|
| 1 | Deploy and placement | 8 instances; coordinator, shard-a-1, shard-a-3, shard-b-2 in us-east-1a; shard-a-2, shard-b-1, shard-b-3 in us-east-1b; only the bench host has a public IP; `deploy.sh` ends with `all nodes on m3-v1` | TODO | `command_outputs/deploy-m3-v1.txt`, `images/M3-01-*.png` |
| 2 | Replicas registered | `kvctl.py status`: 2 shards × 3 replicas `up`, leaders shard-a-1 and shard-b-1 | TODO | `command_outputs/status-initial.txt` |
| 3 | Smoke test and versions | every line `ok`; after `fill demo 300` and a few seconds, the three replicas of each shard at the same `last_v`; `divergence` equal | TODO | `command_outputs/smoke-and-fill.txt` |
| 4 | Reads spread over replicas | after `check demo 300` several times, `reads` (from `/cluster/quorum`) about equal for the replicas of a shard | TODO | `command_outputs/reads-spread.txt` |
| 5 | One follower stopped (shard-a-2) | `fill` and `check` only `200`/`201`; shard-a-2 `stale` after about 15 s | TODO | `command_outputs/one-follower-down.txt`, `images/M3-05-*.png` |
| 6 | Follower restarted | shard-a-2 back at the leader's `last_v`; `received N since start` equals the writes shard-a got while it was stopped | TODO | `command_outputs/follower-restart.txt` |
| 7 | Both followers of shard-a stopped | write to a shard-a key: `503 WRITE_NOT_CONFIRMED` after about 1 s; read: `503 QUORUM_NOT_REACHED`; shard-b keys work; after start the write is readable | TODO | `command_outputs/both-followers-down.txt` |
| 8 | Leader of shard-b stopped | reads of shard-b keys `200`; writes `503 REPLICA_UNAVAILABLE`; shard-a unaffected | TODO | `command_outputs/leader-down.txt` |
| 9 | Every node rebooted | same `last_v` on every replica as before; `check demo 300` all `200` | TODO | `command_outputs/reboot-all.txt` |
| 10 | New lab session | same as 9, in the next session | TODO | `command_outputs/new-session.txt` |
| 11 | Benchmark | 3 runs; non-OK returns 0; divergence equal after each run | TODO | `bench/raw/`, `bench/results.md` |
