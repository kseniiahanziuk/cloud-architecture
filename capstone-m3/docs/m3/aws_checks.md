# M3: checks on AWS

Run on 2026-12-10 in the Learner Lab, us-east-1, release `m3-v1`, following `docs/m3/aws_guide_uk.md`
(check numbers below match its sections). Raw output: `command_outputs/`; screenshots: `images/`.

## Deployment attempts

| Attempt | What happened | Fix |
|---|---|---|
| 1 | `deploy.sh` stopped before changing anything: `capstone-app is the stack of another milestone (Milestone output: 'None')` — the M2 stack was still there | M2 `capstone-app` deleted (guide, step 4); the milestone guard worked as intended |
| 2 | `capstone-app` rolled back. `ShardFromShards` failed: `Invalid rule description` — EC2 refuses `'` in a security group rule description (`followers pull the leader's replication log`); every other resource was cancelled. `cfn-lint` had passed: this is an EC2 API rule, not a template error | description changed to `followers pull the replication log of their leader (M3)` in `iac/app.yaml`; rolled-back stack deleted |
| 3 | stack created; the rollout wait ran from 14:33:06 to `all nodes on m3-v1` at 14:34:34 (the bench host was the last to report) | — (`command_outputs/deploy-m3-v1.txt`) |

## Checks

| # | Check | Expected | Result | Evidence |
|---|---|---|---|---|
| 1 | Deploy and placement | 8 instances; coordinator, shard-a-1, shard-a-3, shard-b-2 in us-east-1a; shard-a-2, shard-b-1, shard-b-3 in us-east-1b; only the bench host has a public IP | As expected. Outputs `Milestone = m3`, `Quorum = N=3 W=2 R=2`; replica SG has the two 8081 rules (coordinator, itself); follower tags point at the leader's private IP | `command_outputs/instances.txt`, `stack-outputs.txt`, `deploy-m3-v1.txt`; `images/M3-01b`–`M3-01h` |
| 2 | Replicas registered | 2 shards × 3 replicas `up`, leaders shard-a-1 and shard-b-1 | As expected, all at version 0 | `command_outputs/status-initial.txt`, `images/M3-02-status-initial.png` |
| 3 | Smoke test and versions | every line `ok`; after `fill demo 300` equal `last_v` per shard; divergence equal | Smoke test all `ok`; 300 × `201` in 2.3 s; shard-a 153/153/153, shard-b 152/152/152; every follower `same data` after 2 requests; `X-Kv-Version: 153` on a PUT | `command_outputs/smoke.txt`, `fill.txt`, `status-after-fill.txt`, `divergence-after-fill.txt`, `put-with-version.txt`; `images/M3-03-status-after-fill.png` |
| 4 | Reads spread over replicas | `reads` about equal per shard | 3 × 300 reads, all `200`. Reads asked per replica: shard-a 304 / 304 / 304, shard-b 299 / 299 / 300 (R = 2: 900 reads → 1 800 requests); no failures, no hedging | `command_outputs/check-3x.txt`, `reads-spread.txt`, `quorum.txt`; `images/M3-04-reads-spread.png` |
| 5 | One follower stopped (shard-a-2) | writes and reads work; shard-a-2 `stale` | 300 updates `200`, 300 reads `200`, 0 wrong values. Leader at 305, shard-a-3 at 305, shard-a-2 `stale` at 153 (leader shows `shard-a-2@153`, lag 152); no failed reads | `command_outputs/before-stop-a2.txt`, `fill-v2-a2-down.txt`, `check-v2-a2-down.txt`, `status-a2-down.txt`; `images/M3-05a`, `M3-05b` |
| 6 | Follower restarted | back at the leader's version; received only the missed range | L1 = 153 (before the stop), L2 = 305 (leader while stopped). After start shard-a-2 is at 305 with `received 152 since start` = L2 − L1 | `command_outputs/status-a2-back.txt`; `images/M3-06-a2-back.png` |
| 7 | Both followers of shard-a stopped | write `503 WRITE_NOT_CONFIRMED` after ~1 s; read `503`; shard-b works; the write appears afterwards | Write to `outage/k003`: `503 WRITE_NOT_CONFIRMED`, version 307, `real 0m1.073s`. Read: `503 QUORUM_NOT_REACHED` (both followers timed out). Write to shard-b (`k000`): `201`. After start: `k003` = `during-outage`, followers `received 1 since start`, leader `unconfirmed writes 1` | `command_outputs/outage-a-before.txt`, `write-a-both-down.txt`, `read-a-both-down.txt`, `write-b-ok.txt`, `status-after-a-outage.txt`, `read-a-after.txt`; `images/M3-07a`, `M3-07b` |
| 8 | Leader of shard-b stopped | reads `200`, writes `503`, shard-a unaffected | Read of `k000`: `200`, `X-Kv-Version: 302`. Write: `503 REPLICA_UNAVAILABLE` (leader timed out). Write to shard-a: `200`, version 308. After start: shard-a 308 × 3, shard-b 302 × 3, lag 0 | `command_outputs/read-b-leader-down.txt`, `write-b-leader-down.txt`, `write-a-ok.txt`, `status-after-b-leader.txt`; `images/M3-08-leader-down.png` |
| 9 | Every node rebooted | same `last_v`; 300 reads `200`; tables kept | Same versions (308 / 302) on every replica that had registered; `received 0 since start`; 300 × `200`, 0 wrong values; both tables in the catalog. shard-b-1 had not finished booting when the status was taken (its followers showed `ConnectionRefused` to it); reads of shard-b were served by its two followers meanwhile | `command_outputs/before-reboot.txt`, `after-reboot.txt`, `check-after-reboot.txt`, `tables-after-reboot.txt`; `images/M3-09-after-reboot.png` |
| 10 | New lab session | as 9, after End Lab / Start Lab | All six `up`, shard-a 308 × 3, shard-b 302 × 3, `received 0 since start`; 300 × `200`, 0 wrong values | `command_outputs/new-session-status.txt`, `new-session-check.txt`; `images/M3-10-new-session.png` |
| 11 | Benchmark | divergence equal after the run, no errors | 1 valid run (`bench/raw/20261210T152011Z-…`): 0 non-OK returns; after the run every follower `same data` (2 requests), versions shard-a 99 653 × 3, shard-b 101 112 × 3. Two other runs discarded (they overlapped; see `bench/results.md`) | `bench/raw/`, `bench/results.md`, `command_outputs/bench-compare.md`; `images/M3-bench-*` |

## Notes

- The final status files of all eight nodes are in `command_outputs/status-final/` (`<node>.json` and the last journal lines in `<node>.log`).
- `log_MB` shows `0.0` in checks 2–10 because the logs then held a few hundred entries (tens of kilobytes).
- In the discarded run, the divergence check reported shard-a-2 and shard-b-2 as `DIFFERENT` with no differing buckets: the second run was still writing, so the trees changed between requests (last versions 242 884 / 242 882 on shard-a). The check is only meaningful with no writes running, as `design.md` says.
