# AI design review — Milestone 2

The defense requires an AI critique of the architecture and an argued accept/refute for 2–3 of its points. The section "Review (model output)" below is the model's answer, copied unedited; the prompt is given above it.

## How the review was produced

- Model and interface: Claude Opus 5.5, claude.ai, with read access to the project folder (not a fresh chat limited to the attached files)
- Date: 2026-12-10
- Material given to the model: `openspec/changes/setup-m2-sharding/proposal.md`, `design.md`, `docs/adr/0004`–`0008`, `iac/app.yaml`. To check claims against code and evidence the model also read `app/kvstore/` (`coordinator.py`, `ring.py`, `client.py`, `shard.py`, `storage.py`, `tables.py`, `__main__.py`), `scripts/deploy.sh`, `deploy/report-status.sh`, `../.github/workflows/m2-pipeline.yml`, `bench/results.md`, the root `README.md` and `capstone-m1/ai_critique.md`.

Prompt used:

```
You are reviewing the architecture of a student project: a light DynamoDB-like key-value
store, milestone 2 of 5 (sharding; replication comes in M3, failure handling in M4,
autoscaling and rebalancing in M5). Constraints: AWS Academy Learner Lab (no IAM role
creation, temporary credentials, $50 budget for all milestones), private subnets without NAT.

Attached: proposal.md, design.md, ADRs 0004-0008, iac/app.yaml.

Critique the design as a senior distributed-systems engineer. For each point give: the
problem, a concrete failure scenario, its severity for M2 specifically, and what you would
change. Do not list problems that the proposal already declares out of scope for M2 unless
the design makes them harder to fix later.
```

## Review (model output)

Scope: the attached documents and template, checked against the code in `app/kvstore/`, the deploy script, the workflow and the benchmark results. Out-of-scope items from the proposal (no durability, no migration, no auth, single coordinator) are raised only where the M2 design makes the later fix harder. Issues are ordered by severity.

### R1. Ring membership is whatever has heartbeated since the coordinator started (high)

Where: `ring.py` → `ShardRegistry.register` (an unknown `shard_id` is added and the ring rebuilt immediately); design.md, "Shard registration" ("The coordinator does not persist the shard list") and the failure table row "Coordinator restarted … `503 NO_SHARDS` until the first one does".

What is wrong: the design treats "no shard registered" as the only unsafe state after a coordinator restart. The unsafe state is "some but not all shards registered". Each shard beats every 5 s on its own phase, so after the coordinator comes back there is a window of up to one heartbeat interval in which the ring contains only the shard that beat first, and every key hashes to it.

Failure scenario:
1. Both shards hold data. The coordinator restarts (systemd restart after a crash, or the reboot you demonstrated in `images/S18-coordinator-reboot.png`).
2. shard-a beats first. Ring = {shard-a}; ring version 1.
3. A client runs `PUT /tables/t/items/k` for a key that belongs to shard-b. The coordinator sends it to shard-a, which stores it without checking ownership (`storage.apply` has no notion of the ring). The client gets `201`.
4. Two seconds later shard-b beats. Ring = {shard-a, shard-b}. Reads of `k` now go to shard-b and return the value from before step 3. The acknowledged write is invisible, and the older value has come back.
5. During the same window, reads of shard-b keys return `404`, which the client cannot tell from a real miss.

The same mechanism makes two other operations behave differently from what the design says:
- `DELETE /cluster/shards/{id}` is undone by the shard's next heartbeat, because a removed ID is "unknown" again and `register` re-adds it. Removal is sticky only if the instance is stopped.
- Any new ID (a typo in `KvShardId`, a test process on the bench host) joins the ring at once and moves about a third of the keys away from where they are stored. The proposal says the demo adds shards only to an empty store; nothing in the code enforces that.

Why it matters beyond M2: the design's answer to "Is your coordinator a bottleneck?" is several coordinators behind a load balancer computing the same ring. They compute the same ring only if they see the same membership, and with heartbeat-derived membership two coordinators will disagree whenever their heartbeat histories differ. In M3 the misrouted write in step 3 would also be fsynced and replicated, so it stops being a transient problem.

What I would change: make membership configuration, not discovery. Pass the expected shard set to the coordinator (a tag such as `KvShards=shard-a,shard-b`, or a file next to `catalog.json`), accept registrations only for those IDs, and answer `503 RING_INCOMPLETE` until all of them have registered. Heartbeats then only update URL and liveness. Adding or removing a shard becomes an explicit, persisted change with a version number, which is also what M5 migration needs. A cheap second guard: send `ring_version` with every internal call and let the shard refuse keys it does not own under that version.

### R2. The deploy job has not run from GitHub Actions, and without secrets it reports success (high for grading, low for the system)

Where: ADR 0008, "To verify" ("A run from GitHub Actions has not been made"); `m2-pipeline.yml` → job `deploy`, step "Lab credentials present?".

What is wrong: the M2 task asks for a pipeline that deploys infrastructure and application. What the evidence shows is `deploy.sh` run from CloudShell (`command_outputs/deploy-m2-*.txt`), plus a `test` job. When the secrets are missing, the deploy job prints a notice and finishes green, so the Actions page shows a successful pipeline that deployed nothing. At the defense that is the first thing that can be checked.

What I would change: during one lab session, paste the three secrets and push a trivial change to `main` (or run `workflow_dispatch`), and keep the run URL and its step summary next to the CloudShell evidence. Make the missing-secrets case visible: on `main`, a deploy job without credentials should fail (`exit 1` in that step) rather than pass with a notice, because a green deploy job is read as "deployed". Put the secrets in a GitHub environment with a required reviewer: they carry everything `voclabs` can do in the account, and right now any workflow change merged to `main` can use them.

### R3. Any edit to the launch template replaces all four instances, and the coordinator's catalog goes with it (medium)

Where: `iac/app.yaml` → every instance uses `Version: !GetAtt NodeLaunchTemplate.LatestVersionNumber`; root volume `DeleteOnTermination: true`; design.md, "Risks" (AMI pinned because a new AMI "replaces every instance"); ADR 0008, Consequences ("The table catalog survives because the coordinator writes it to disk").

What is wrong: CloudFormation documents the launch template `Version` of `AWS::EC2::Instance` as "Update requires: Replacement". Pinning the AMI avoids one cause, but any change to `LaunchTemplateData` (user data, metadata options, the volume tag, credit specification) creates a new version, and the new `LatestVersionNumber` replaces every instance in the same update. A replaced coordinator gets a new private IP and a new root volume, so `catalog.json` is gone: the catalog survives reboots, not replacements. The shards' `KvCoordinatorUrl` tag follows through `GetAtt`, but they are being replaced too.

Why it matters: in M2 the shard data is lost on any restart anyway, so the practical loss is the table definitions. In M3 the same mechanism deletes every replica's log at once, which is the one failure replication cannot recover from.

What I would change: pin the launch template version explicitly (a parameter, or `DefaultVersionNumber` with a deliberate default bump), so that changing the template and rolling it onto instances are two separate decisions. Keep the catalog somewhere that outlives the instance: a small object in the artifacts bucket is reachable through the gateway endpoint and costs nothing measurable. Add "launch template edits replace every node" to the design's Risks next to the AMI note, and preview every template change with a change set.

### R4. Shard registration has no authentication, and identity is a string (medium)

Where: `ring.py` → `register` ("a restarted shard may come back with a new IP": `known.url = url`); `iac/app.yaml` → `CoordinatorFromBench` and `CoordinatorFromShards` both open port 8080.

What is wrong: the public API and the cluster API share port 8080, and the bench host is allowed to reach it. One request from the bench host, `POST /cluster/shards {"shard_id":"shard-a","url":"http://<any unused address>:9"}`, redirects half the key space to an address that does not answer. Every request for those keys gets `503` until shard-a's next heartbeat overwrites the URL again, and the two writers then flap the URL every few seconds. Two processes started with the same `--shard-id` by mistake do the same thing without any attacker.

Severity for M2: medium. Authentication is out of scope, but this is not a client-facing auth question; it is cluster membership, and the M4 MCP task will put an agent on the same port.

What I would change: serve `/cluster/*` on a separate port that only the shard security group may reach, or at least refuse `POST /cluster/shards` from addresses outside the private subnets. Refuse a URL change for a known ID unless the old URL has been stale for 3 intervals, and log it as a warning. In M4, a shared secret per deployment (an object in the artifacts bucket that the instance role can read) would close the rest.

### R5. Retries and timeouts make some write outcomes ambiguous, and the design describes only one case (low–medium)

Where: `client.py` → `ShardClient.call` (one retry on a reused connection); design.md, "Failure behaviour", last row and the paragraph under the table.

What is wrong: the design notes that a retried `delete` can answer `404` although the delete happened. Two more cases follow from the same code:
- `PUT` with `If-None-Match: *`: the first attempt creates the item, the connection breaks before the answer, the retry gets `409 ITEM_EXISTS`. The client is told its conditional create failed when it succeeded.
- A read timeout (3 s) is not retried and is reported as `503 SHARD_UNAVAILABLE`, but the shard may have applied the request. The same code is used when the connection could not be opened at all, where the request was certainly not applied.

Why it matters: in M3 these become the normal shape of a write (a leader that has stored and maybe replicated an entry). Settling the semantics now costs less.

What I would change: do not retry conditional puts and deletes, or send a request ID that the shard remembers for a short time and answers from on a repeat. Split the error codes: `SHARD_UNAVAILABLE` only when nothing was sent, a separate code (`OUTCOME_UNKNOWN`) after a send timeout.

### R6. The benchmark baseline is one run per configuration and does not identify the bottleneck (medium)

Where: `bench/results.md`, "Choosing the thread count", "Observations".

What is wrong: the document is honest about the gaps, but M3 and M5 will be compared against it, so the gaps carry forward:
- One run per configuration, while the two trial series at 8 threads gave READ p99 of 19.7 and 12.2 ms. A difference of that size in M3 would be inside the noise.
- The baseline runs at 8 threads, past the knee at 4. At saturation, latency is mostly queueing, so a later change that adds work anywhere will show as a large p99 change whether or not the change itself is slow. A run at the knee is a better second reference.
- Coordinator and shard CPU were not captured, so "the coordinator is the limit" is an expectation. With `CpuCredits: standard`, the result also depends on each node's credit balance at the start, which was captured for one unnamed instance.
- shard-b is in us-east-1b and the coordinator in us-east-1a, so about half of the requests cross an AZ. Per-shard latency was not reported, so the effect is unknown.
- The dips are about 60 s apart (at 50 s and 110 s). The status reporter runs every 30 s on each node, so it is a candidate but does not obviously match the period. It can be tested directly: stop `kvstore-status.timer` for one run and see whether the dips disappear.

What I would change: three runs per configuration with median and range; one run at 4 threads; record each node's CPU and credit balance before and after (the status reporter can add `/proc/loadavg` and a CPU sample to the JSON it already uploads); report latency per shard, which needs a per-shard timer in the coordinator.

### R7. The third AZ that M1 accepted for the start of M2 was not added (medium, M3)

Where: `capstone-m1/ai_critique.md`, response to R2 ("a third pair … is added to `iac/network.yaml` at the start of M2, before any stack imports the exports"); README, M2 "What changed" ("the third AZ is still not used").

What is wrong: the cheap moment named in the M1 response has passed: `capstone-app` now imports the network exports. Adding subnets is still possible, because new exports do not touch the imported ones, so this is a promise not kept rather than a lock-in. M3 places three replicas in two AZs, which is exactly the 2 + 1 problem the M1 review described.

What I would change: either add the third subnet pair before the M3 stack is created and place one replica per AZ, or record in an ADR why it is deferred again, so the M1 response and the M2 state do not contradict each other at the defense.

### R8. Dropping a table races with writes in flight (low)

Where: `coordinator.py` → `delete_table`; `storage.py` → `put` (`setdefault` creates the table namespace on first write).

Failure scenario: a client deletes `t` while another client's `PUT` to `t` is between the coordinator's catalog check and the shard. `drop_table` empties the shard, then the `PUT` arrives and recreates the namespace with one item. The catalog entry is gone, so the item is unreachable. If someone later creates a table named `t` again, the item reappears in the new table.

What I would change: give each table definition a generation (a random ID or a counter) at creation, pass it in every internal call and store data under it. Old generations then cannot leak into a new table, and a dropped generation can be cleaned up lazily.

### R9. Partition queries cannot read a partition larger than 1 000 items (low)

Where: `storage.py` → `op_query` (limit 1–1 000); ADR 0006.

What is wrong: there is no continuation token, so a partition with more than 1 000 items cannot be read in full through the API. ADR 0006 recommends putting low-cardinality values in the sort key, which is exactly how partitions grow large.

What I would change: return the last sort key read and accept `start_after`, the way DynamoDB returns `LastEvaluatedKey`. It is a few lines in `query` and keeps the API contract stable before M3 copies it to three replicas.

### Sources

- AWS CloudFormation, `AWS::EC2::Instance LaunchTemplateSpecification` (`Version`: "Update requires: Replacement"): https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/aws-properties-ec2-instance-launchtemplatespecification.html

## Points and my response

For each point: the model's claim in my own words, my decision with the argument, and what changed in the code or ADRs if accepted.

1. **R3: any edit to the launch template replaces every instance and takes the coordinator's catalog with it. Accepted.** The CloudFormation reference the model cites lists the launch template version of `AWS::EC2::Instance` as requiring replacement, and in M3 a replacement would delete every replica's log. Changed in M3: ADR 0012 records that a replacing template change cannot run in place and requires a change-set preview before every template change; `deploy.sh` refuses to update a stack of another milestone. Pinning the launch template version and moving the catalog to S3 are not done yet.

2. **R7: the third AZ promised in the M1 response was not added. Accepted.** The promise in `capstone-m1/ai_critique.md` was not kept, and M3 does place three replicas in two AZs. Changed: M3 ADR 0012 records the decision to stay with two AZs, the outage cases it leaves (corrected after the M3 critique) and the third subnet pair as the fix.

3. **R6: the baseline is one run per configuration and does not identify the bottleneck. Accepted in part.** Changed in M3: the benchmark records per-node CPU, replica state and read counts with every run, and the M3 results name the coordinator as the busiest node, with the limits of that measurement. Not done: three runs per configuration, a run at the 4-thread knee and per-shard latency; they need a lab session with enough CPU credits on the coordinator and are planned for the M5 comparison.

## Points not taken up

- **R1** (ring membership from heartbeats): accepted as real and repeated in the M3 critique (R1); the fix, an expected shard set, is the first M4 task.
- **R2** (the deploy job has not run from GitHub Actions): to be shown with the M3 pipeline, which replaces the M2 deploy job.
- **R4** (registration without authentication on the API port): cluster membership authorisation is planned together with the M4 MCP authorisation work.
- **R5** (ambiguous write outcomes after retries): carried into M3 and raised again there (M3 R6); request IDs go with M4.
- **R8** (drop table racing with writes in flight): table generations are a small change, not needed for any milestone requirement so far.
- **R9** (no paging for partitions above 1 000 items): YCSB and the checks never query partitions that large; noted for later.
