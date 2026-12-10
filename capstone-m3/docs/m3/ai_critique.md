# AI design review — Milestone 3

The defense requires an AI critique of the architecture and an argued accept/refute for 2–3 of its points. The section "Review (model output)" below is the model's answer, copied unedited; the prompt is given above it.

## How the review was produced

- Model and interface: Claude Opus 5.5, claude.ai, with read access to the project folder (not a fresh chat limited to the attached files)
- Date: 2026-12-10
- Material given to the model: `openspec/changes/setup-m3-replication/proposal.md`, `design.md`, `docs/adr/0009`–`0012`, `iac/app.yaml`, `app/kvstore/replica.py`, `quorum.py`, `replog.py`. To check claims against code and evidence the model also read `app/kvstore/ring.py`, `coordinator.py`, `storage.py`, `client.py`, `scripts/deploy.sh`, `bench/results.md`, `docs/m3/aws_checks.md`, `command_outputs/instances.txt`, `openspec/changes/setup-m3-replication/tasks.md`, the root `README.md`, `../.github/workflows/` and the git history of the repository.

Prompt used:

```
You are reviewing the architecture of a student project: a light DynamoDB-like key-value
store, milestone 3 of 5 (replication; conflict resolution and failure handling come in M4,
autoscaling and rebalancing in M5). Constraints: AWS Academy Learner Lab (no IAM role
creation, temporary credentials, at most 9 instances, $50 budget for all milestones),
private subnets without NAT, Python standard library only on the nodes.

Attached: proposal.md, design.md, ADRs 0009-0012, iac/app.yaml, app/kvstore/replica.py,
quorum.py, replog.py.

Critique the design as a senior distributed-systems engineer. For each point give: the
problem, a concrete failure scenario with the sequence of events, its severity for M3
specifically, and what you would change. Check in particular the acknowledgement rule, the
quorum read, the log format and start-up, and the behaviour when replicas restart or lose
their disks. Do not list problems the proposal declares out of scope for M3 unless the
design makes them harder to fix later.
```

## Review (model output)

Scope: the attached documents and code, checked against the rest of `app/kvstore/`, the deploy script, the AWS checks, the benchmark and the repository state. The acknowledgement rule, the quorum overlap argument and the empty-follower gate are sound as written; the points below are where the design, the code or the evidence fall short of them. Ordered by severity.

### R1. Ring membership still comes from heartbeats, and misrouted writes are now durable (high)

Where: `ring.py` → `ShardRegistry.register` (a shard joins the ring when its first replica registers); design.md, "Registration and status" ("keeps nothing on disk about replicas"); `replica.py` → `write` (no check that the key belongs to this shard); `scripts/deploy.sh` → `restart_old_nodes` (reboots every node at once).

What is wrong: after the coordinator starts, the ring contains only the shards whose replicas have registered so far. If shard-a's replicas register before shard-b's, the ring is {shard-a} and every key routes to shard-a's leader. The leader plans, fsyncs and replicates the write without asking whether the key is its own.

Failure scenario:
1. A new lab session starts, or a deploy reboots all eight nodes. Replicas replay their logs (about 130 MB each after one benchmark run), so they register at different times; shard-b-1 had not finished booting in your check 9.
2. shard-a-1 registers first. Ring = {shard-a}.
3. A client writes key `k` owned by shard-b. shard-a-1 stores it at its next version, a follower confirms, the client gets `201` with `X-Kv-Version`.
4. shard-b's replicas register. Reads of `k` go to shard-b and return the older value. The acknowledged write sits on three disks of the wrong shard for good: nothing ever reads or removes it, and the Merkle check compares replicas of one shard, so it cannot see it.

Checks 9 and 10 rebooted everything but wrote nothing during start-up, so they could not have shown this.

Why it matters: in M2 the same window lost an in-memory write. In M3 it produces a durable, replicated, acknowledged write that is invisible, which is the failure replication was added to prevent. M5 rebalancing will also need a ring that changes only on purpose.

What I would change: give the coordinator the expected shard set from configuration (a tag such as `KvShards=shard-a,shard-b`, written by the template), refuse unknown shard IDs, and answer `503 RING_INCOMPLETE` until every expected shard has a registered leader. On the leader, reject writes for keys outside its shard: pass `ring_version` and the shard ID with every internal write and compare. Either change alone closes the window; both are a few lines.

### R2. Versions from different histories are compared as if they were one sequence (high)

Where: `quorum.py` → `newest`, `merge_get` (`max` by `version`); `storage.py` → `read_op` (answers carry `version`, not `log_id`); `replica.py` → `write` (`ensure_id` creates a new history on the first write of an empty leader); design.md, "Lost disks" and "Consistency" ("The entry is never taken back").

What is wrong: a version is only meaningful together with its log ID, but read answers do not carry the log ID, so the coordinator merges answers from different histories by number. A leader with an empty log cannot tell "first boot of a new cluster" from "my disk was lost", and in both cases it starts a new history and accepts writes.

Failure scenario (leader replaced or its volume lost, which design.md lists as a possible event):
1. shard-a's followers are at version 99 653, history `A`. shard-a-1 comes back with an empty log.
2. A client writes key `x`, which does not exist in history `A`. shard-a-1 creates history `B`, stores `x` at version 1 and answers `503 WRITE_NOT_CONFIRMED`, because the followers refuse its log (`LOG_MISMATCH`).
3. A read of `x` that asks shard-a-1 and a follower gets "found at 1" and "not found at 0". The coordinator returns `x`. A read that asks the two followers returns `404`. Two of three read orders return a write that was never acknowledged.
4. A key that exists in `A` at version 40 and is written in `B` at version 50 000 (after enough unconfirmed writes) is returned with the unconfirmed value.
5. The manual recovery in design.md (promote a follower) then discards history `B`, so "the entry is never taken back" does not hold in this case.

Severity for M3: failover and disk-loss recovery are out of scope, but this decides how M4 failover can work. Failover means a new leader with an existing history and a newer epoch. Unless answers identify their history and epoch, the coordinator cannot tell the old leader's late answers from the new leader's.

What I would change: a leader that starts with an empty log should not open a history on its own. Before its first write it can ask its followers for their `last_version` and `log_id` and refuse writes (`503 LEADER_EMPTY`) if any follower has entries. A first-time bootstrap is then an explicit flag or tag. Put `log_id` in every read answer and let the coordinator drop answers whose log ID is not the one held by a majority of the shard's registered replicas. In M4, extend the log ID to an epoch number and compare (epoch, version) pairs.

### R3. The M3 pipeline does not exist, and the M2 pipeline still deploys (high for grading)

Where: `tasks.md` 5.3 (`[x] .github/workflows/m3-pipeline.yml; m2-pipeline.yml no longer deploys`); README, M3 file table and "What changed"; ADR 0012, Decision; `docs/m3/aws_guide_uk.md`, the section that refers to `images/M3-pipeline-test.png`.

What is wrong: `.github/workflows/` contains only `m2-pipeline.yml`, and no commit on any branch (`git log --all -- .github/workflows/m3-pipeline.yml`) has ever contained `m3-pipeline.yml`. `m2-pipeline.yml` still has its `deploy` job. The screenshot the guide names is not in `images/`. So the M3 code has no CI at all, the task list marks the item done, and three documents describe a file that is not there. The assignment says the M2 pipeline "will carry you through the remaining milestones", so this will be checked.

Failure scenario: with lab secrets in the repository, a push to `main` that touches `capstone-m2/**` or `capstone-m1/iac/**` runs M2's `deploy.sh`, which has no milestone guard, against the M3 `capstone-app` stack. The M2 template has `ShardA`/`ShardB` where M3 has `ShardA1` … `ShardB3`. I have not run a change set; my expectation is that the update fails on the 9-instance limit while creating the new instances and rolls back. If it got through, the cleanup phase would delete the six replicas and their logs.

What I would change: add `m3-pipeline.yml` (the test job from M2 pointed at `capstone-m3/`, with the 7-process local YCSB run the guide describes, and the deploy job calling `capstone-m3/scripts/deploy.sh`), remove the deploy job from `m2-pipeline.yml`, and add the same milestone guard to M2's `deploy.sh`. Untick 5.3 until the file is committed and a run is green.

### R4. ADR 0012's AZ analysis does not match the placement, and misses the coordinator (medium)

Where: ADR 0012, Consequences ("An AZ outage in us-east-1b would leave shard-a with one replica (no quorum) and shard-b with one replica (no leader)"); placement in `command_outputs/instances.txt`.

What is wrong: with the deployed placement, us-east-1b holds shard-a-2, shard-b-1 and shard-b-3. If it fails, shard-a keeps shard-a-1 (leader) and shard-a-3, so it keeps reads and writes; shard-b keeps only shard-b-2, so it loses both. The ADR's sentence is wrong for shard-a. The bigger gap is us-east-1a: it holds the coordinator (and the bench host), so its loss makes the whole store unreachable, although shard-b would still have its leader and a follower. The single coordinator is out of scope, but its AZ is the real single point of failure, and the ADR should say so.

Why it matters: "When does your system behave as CP, and when as AP? Give a concrete scenario" is a control question, and this ADR is where the answer will be checked.

What I would change: correct the sentence and add the us-east-1a case. If the third subnet pair is added before M4, place one replica of each shard per AZ; with two AZs, state that the system survives the loss of us-east-1b only for shard-a and not at all for us-east-1a.

### R5. Deploys still reboot every node at once (medium)

Where: `scripts/deploy.sh` → `restart_old_nodes`; ADR 0008 (M2), Consequences ("Rolling one node at a time only makes sense once replicas exist (M3)").

What is wrong: M3 has replicas, and the deploy still reboots all eight instances together. Every deploy is a full outage of both shards and the coordinator, and every deploy opens the window in R1.

What I would change: roll the nodes in order, using the status files the rollout wait already reads: followers one at a time (wait until each is registered with lag 0), then the leader (writes of that shard pause for one reboot, reads continue from the followers), the coordinator last. With W = R = 2 that keeps every shard readable during a deploy, which is a demonstrable result of replication.

### R6. Write outcomes are ambiguous in more cases than the design names (medium)

Where: `replica.py` → `write` (the client request waits for `_write_lock` with no time limit before the 1 s acknowledgement wait starts); `client.py` → retry on a reused connection, `timeout` 3 s; design.md, "Write path", step 6 and "The coordinator's timeout … is longer than the leader's 1 s, so the client receives the leader's own answer".

What is wrong: the 3 s against 1 s argument covers only the acknowledgement wait. Time spent queueing for `_write_lock` comes before it. When fsync stalls (an EBS hiccup, or a busy volume during a follower's catch-up read from the file), writes queue behind the lock, the coordinator's read timeout fires first, and the client gets `503 REPLICA_UNAVAILABLE`, a code that says "not reached", for a write that is then logged and replicated. Separately, the M2 retry on a stale keep-alive connection still applies to writes: a `PUT` with `If-None-Match: *` can be stored by the first attempt and answered `409 ITEM_EXISTS` on the retry, and a retried update is logged twice with two versions.

What I would change: give every write a request ID from the coordinator; the leader keeps recent IDs (they can go into the log entry, so followers have them too) and answers a repeat with the original result. Have the leader refuse a write with `503` if it waited more than, say, 1 s for the lock, before planning it. Report a timeout after the request was sent with its own code (`WRITE_OUTCOME_UNKNOWN`), not `REPLICA_UNAVAILABLE`.

### R7. Single-key reads are not linearizable, and the fix is cheaper than the design assumes (medium)

Where: design.md, "Consistency" ("Not monotonic … Fixing it would mean the leader answers reads only up to the version W replicas have, which changes the measured write path"); ADR 0011, "Not guaranteed".

What is wrong: the documents describe the effect correctly. Two things are missing. First, M2's design called single-key operations linearizable; M3 gives that up, and the documents should say so in those words, since "linearization" is an M2 control question that will come up again. Second, the fix does not have to touch the write path. The leader already knows its commit point: the highest version that W − 1 followers have confirmed. If a leader's read answer includes `commit_version`, the coordinator can see when the winning answer is newer than the commit point and either wait (up to the acknowledgement timeout) until it is committed, or return the other replica's answer. Only reads of keys with a write in flight pay for it.

What I would change: state the consistency level as "reads see the latest acknowledged write; not linearizable, not monotonic" in ADR 0011, and either implement the commit-point check or list it for M4 together with versioning.

### R8. The benchmark explanation goes further than the measurements (medium)

Where: `bench/results.md`, "Why p99 changed", "Which node limits".

What is wrong:
- One run against one M2 run. The M2 trials at 8 threads gave READ p99 of 19.7 and 12.2 ms for identical settings, so the +112 % READ p99 in M3 cannot be separated from run-to-run noise with one run each. The doubled write averages are large enough to be real; the tail numbers are not established.
- "The coordinator limits" rests on a 5-minute CloudWatch average of 38.5 %. The run phase lasted about 3 minutes, so the average includes idle time and is not a saturation measurement. That the coordinator later ran out of CPU credits shows it used more than its baseline, not that it limited this run.
- "8 / 11.9 ms ≈ 670 ops/s" is the closed-loop identity (throughput = threads / latency). It confirms the numbers are consistent; it does not say why latency rose.
- design.md names fsync time on gp3 as the main write-path risk, "to be measured". It was not measured, so the +6 ms on writes has no breakdown.

What I would change: time the parts of the write path in the leader and publish them in its status: lock wait, fsync, acknowledgement wait (p50 and p99 since start is enough). That decomposes the +6 ms directly and is a natural start for the M4 metrics. Repeat the run at least three times with credit balances checked first, and add a 4-thread run to both M2 and M3 so that latency is also compared away from saturation.

### R9. A failed append leaves a damaged line in the middle of the log (low)

Where: `replog.py` → `append` (write, flush, fsync; on an exception `last_version` and the offsets are not updated, but the bytes may already be in the file); ADR 0011, Consequences (no trimming, about 1.3 KB per entry measured).

Failure scenario: the root volume fills up (the OS shares the 8 GiB with the log, which grows by about 130 MB per benchmark run). `write` stores part of a batch and raises `ENOSPC`. The leader's request fails, which is correct. The next successful append writes after the partial line, so the file now has a damaged line before valid ones. At the next start `open` raises `LogCorrupted` ("in the middle of the log") and the replica refuses to start. The same happens if `fsync` reports an I/O error, after which Linux gives no guarantee about what reached the disk.

What I would change: on any exception in `append`, truncate the file back to the position recorded before the write and fsync, or stop the process so that start-up handles a damaged last line as designed. Add free disk space to the replica status, and an alert on it in M4.

### R10. W = 2 redefines W relative to the assignment (low, defense risk)

Where: ADR 0009, Context ("W in this ADR counts the leader … The course asks for … W = 1 for single-leader").

What is wrong: nothing technical. The assignment defines W as the replicas that durably ack a write and gives W = 1 for single-leader. The ADR argues for W = 2 (leader + one follower) and shows the W = 1, R = 2 case violates R + W > N. The reasoning is correct, but it departs from the assignment's numbers, and an examiner will ask about it.

What I would change: add one sentence to ADR 0009 saying the deviation is deliberate, and keep the test `Quorum.test_overlap_holds_for_every_choice_of_replicas` ready to show at the defense.

### R11. Confirmations are not authenticated, and the log ID is public inside the VPC (low)

Where: `replica.py` → `fetch` (a request with a valid follower ID, the leader's log ID and `after` up to the leader's last version counts as a confirmation); `/internal/replication/status` returns `log_id` and `last_version`; `iac/app.yaml` → `ShardFromShards`, `ShardFromCoordinator`.

What is wrong: any process that can reach a leader's port 8081 (every replica of either shard, and the coordinator) can read the log ID and then send `follower=shard-a-2&after=<leader's last version>&log_id=<id>`. The leader then counts a durable copy that does not exist, and W = 2 is satisfied with one real copy. It needs a bug or a compromised node, so it is low for M3; it is the kind of question M4 asks about agent authorisation.

What I would change: for M4, a per-deployment secret (an object in the artifacts bucket that `LabRole` can read) sent as a header on internal requests. Until then, mention in ADR 0010 that confirmations are trusted by ID.

### R12. Hedged reads add load when the cluster is already slow (low)

Where: `quorum.py` → `QuorumReader.read` (after 50 ms a third replica is asked, with no limit on how often).

What is wrong: the clean run hedged 32 reads, so it is harmless at that load. When latency rises above 50 ms for most reads (the discarded run with a throttled coordinator is an example), every read sends three requests instead of two, and the extra requests go through the coordinator, which is the most loaded node.

What I would change: cap hedges at a share of reads (for example 5 % over the last second) or set the delay from the observed p95 of replica answers.

### Sources

- AWS CloudFormation, `AWS::EC2::Instance LaunchTemplateSpecification` (`Version`: "Update requires: Replacement"), relevant to ADR 0012's warning that template changes replace replicas: https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/aws-properties-ec2-instance-launchtemplatespecification.html

## Points and my response

For each point: the model's claim in my own words, my decision with the argument, and what changed in the code or ADRs if accepted.

1. **R4: ADR 0012's AZ analysis is wrong for shard-a and misses the coordinator's AZ. Accepted.** The placement in `command_outputs/instances.txt` puts shard-a-1 and shard-a-3 in us-east-1a, so a us-east-1b outage leaves shard-a with its leader and one follower, which is a full write and read quorum; the ADR said the opposite. The model is also right that the real single point of failure is us-east-1a, because the one coordinator is there. Changed: the Consequences paragraph of ADR 0012 now describes both outages correctly and names the coordinator's AZ.

2. **R8: the benchmark explanation claims more than one run and a 5-minute CPU average can show. Accepted in part.** One M3 run against one M2 run does not establish the p99 changes: the M2 trials at 8 threads already differed by 7.5 ms in READ p99 for identical settings. "The coordinator limits" rested on a 5-minute average over a 3.5-minute run phase, which is not a saturation measurement. What I keep: the write averages doubled (5.4 → 11.8 ms for updates, 5.7 → 11.9 ms for inserts), and averages move far less between runs than p99, so the conclusion that replication roughly doubles the write path stands. Changed: `bench/results.md` now says the coordinator is the busiest node rather than the limit, states that tail changes are not established by one run, and says that the closed-loop formula only checks consistency. Timing lock wait, fsync and acknowledgement wait inside the leader is planned for the M4 metrics.

3. **R10: W = 2 departs from the assignment's "W = 1 for single-leader". Refuted as a problem, wording added.** The assignment also requires R + W > N. With N = 3 and W = 1 that leaves only R = 3, which turns every single replica outage into failed reads; ADR 0009's table shows all combinations, and `Quorum.test_overlap_holds_for_every_choice_of_replicas` shows that W = 1, R = 2 has read and write sets that do not meet. W = 2 counts the leader's own fsync plus one follower, which is the definition "replicas that durably ack a write". Changed: one sentence in ADR 0009, Context, says the deviation is deliberate.

### Other accepted points

- **R3: no M3 pipeline in the repository, and the M2 pipeline still deploys. Accepted.** `.github/workflows/m3-pipeline.yml` is added and the deploy job of `m2-pipeline.yml` is disabled (`if: false`) in the same commit as this file; task 5.3 stays open until a green run exists.
- **R1: ring membership comes from heartbeats, so a write during start-up can land on the wrong shard and stay there durably. Accepted, not fixed in M3.** The window exists only while the replicas register after a reboot of everything; the rollout wait in `deploy.sh` and `kvctl.py status` show when all six are back, and the checks wrote nothing before that. The fix the model proposes (expected shard set from a tag, `503 RING_INCOMPLETE`, and leaders refusing keys outside their shard) is the first M4 task, because M4 also needs it for failure handling.

## Points not taken up

- **R2** (versions from different histories compared as one sequence): real, but it appears only after a leader loses its disk, which needs failover to handle; it shapes the M4 failover design (epoch plus version), not M3.
- **R5** (rolling deploys): a deploy is a planned outage in M3, documented in the guide; rolling restarts belong with failover in M4.
- **R6** (ambiguous write outcomes from lock queueing and the client retry): accepted as a description; request IDs and a separate `WRITE_OUTCOME_UNKNOWN` code go with M4 conflict handling.
- **R7** (reads not linearizable): already stated in design.md and ADR 0011; the commit-point check is listed for M4 together with versioning.
- **R9** (partial append after `ENOSPC` corrupts the middle of the log): correct; low risk at the measured 130 MB per benchmark run on an 8 GiB volume; truncate-on-failure is a small fix for M4.
- **R11** (confirmations not authenticated): low for M3, it needs a compromised node inside the VPC; noted for the M4 authorisation work.
- **R12** (unbounded hedging): the clean run hedged 32 of about 100 000 reads; a cap belongs with the M4 latency metrics.
