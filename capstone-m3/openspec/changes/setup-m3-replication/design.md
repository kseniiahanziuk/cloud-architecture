# Design

## Context

See `proposal.md`. Decisions with their alternatives are in ADRs 0009 to 0012; this document shows how the pieces fit together, what happens on each path, and how the system behaves when replicas fail. Everything M2 decided (API, ring, routing key, runtime, delivery) stays as it was unless a section below says otherwise.

## Goals / Non-Goals

**Goals**

- A write that the client saw succeed is on the disks of at least W = 2 of the 3 replicas of its shard.
- A read returns the latest acknowledged write of its key (R + W > N), and reads are spread over all three replicas.
- One replica of a shard down: reads and writes of that shard keep working with no client-visible timeouts.
- Every replica can restart, alone or together with all others, and comes back with its data from its own disk; a follower that restarts receives only the entries it missed.
- The M2 benchmark, repeated, shows what replication costs.

**Non-Goals**

- Failover, conflict resolution, rebalancing (see proposal, Out of scope).

## Topology

```
                     no inbound from the internet
 ┌──────────── VPC 10.20.0.0/16 (capstone-network, M1) ───────────────────────────────────────┐
 │ public A  10.20.0.0/24   bench host (t3.small) ── Session Manager, YCSB, kvctl.py           │
 │                                │ :8080                                                     │
 │ private A 10.20.10.0/24  coordinator (t3.micro) :8080  ── writes to leaders, quorum reads   │
 │                                │ :8081 to every replica                                    │
 │ private A (us-east-1a)                         private B (us-east-1b)                      │
 │   shard-a-1  LEADER of shard-a                   shard-a-2  follower of shard-a            │
 │   shard-a-3  follower of shard-a                 shard-b-1  LEADER of shard-b              │
 │   shard-b-2  follower of shard-b                 shard-b-3  follower of shard-b            │
 │   every replica: /var/lib/kvstore/replication.log on its own 8 GiB gp3 volume              │
 │   followers ──GET /internal/replication/log (long poll)──► their leader, port 8081         │
 │                                                                                            │
 │ private route table: local + S3 gateway endpoint ───────────────────────────────────────────┼─► S3: capstone-artifacts-<acct>
 └────────────────────────────────────────────────────────────────────────────────────────────┘
```

Security groups: the coordinator accepts 8080 from the bench host and from the replicas (heartbeats); replicas accept 8081 from the coordinator and from other replicas (replication); the bench host accepts nothing. Placement and the instance budget are in ADR 0012.

## Components

| Module | Runs on | Responsibility |
|---|---|---|
| `storage.py` | every node | Versioned store: table → partition key → sort key → (item or tombstone, version); table floors for dropped tables; `plan_write` (check a write against the state, build the entry), `read_op` (versioned answers); `Store` for single mode; Merkle bucket index |
| `replog.py` | replicas | The log file: append with fsync, read after a position, check and replay at start, log ID |
| `replica.py` | replicas | Leader write path and acknowledgement wait; serving the log to followers; follower pull loop and catch-up; versioned reads; registration and heartbeat with replication status |
| `quorum.py` | coordinator | Quorum reads: replica order, parallel requests, replacement and hedging, merging answers by version |
| `ring.py` | coordinator | Ring (unchanged) and `ShardRegistry`: replicas per shard, leader, stale and suspect replicas, round-robin order |
| `merkle.py` | both | Merkle tree over the store's 256 buckets; walking two trees to find differing keys |
| `coordinator.py` | coordinator | Public API; writes to the leader, reads through the quorum; `/cluster/*` |
| `client.py` | both | Keep-alive HTTP client (M2), now also for GET requests and per-request timeouts |

## Write path (W = 2)

Example: `PUT /tables/usertable/items/user42`, key owned by shard-b.

1. Coordinator: validates the table and key as in M2, finds shard-b on the ring, takes its leader (`shard-b-1`) from the registry. No leader registered → `503 NO_LEADER`.
2. `POST http://<shard-b-1>:8081/internal/put`.
3. Leader, under its write lock (one write at a time per shard): `plan_write` checks the request against the current state (`If-None-Match: *`, update of a missing item → `409` / `404`, nothing logged), builds the entry with the *result* (the full new item), gives it version `last + 1`, appends it to `replication.log` and fsyncs, applies it to memory. Releases the lock.
4. Leader wakes the followers' waiting fetches. Each follower receives the entry, appends it to its own log (fsync), applies it and sends its next fetch with `after=<version>`. That fetch is the confirmation.
5. Leader waits, outside the lock, until W − 1 = 1 follower's confirmed position is at or past the version; then answers `200` with the item and the version. The coordinator returns `201`/`200` with `X-Kv-Version`.
6. No confirmation within 1 s (`--ack-timeout`): `503 WRITE_NOT_CONFIRMED` with the version. The entry stays in the leader's log, so the write's outcome is unknown: it reaches the followers when one of them is back, and a later read may return it.

The coordinator's timeout for a replica call is 3 s, longer than the leader's 1 s, so the client receives the leader's own answer.

## Read path (R = 2)

1. Coordinator takes the shard's replicas in the order `ShardRegistry.read_order()` gives: sorted by ID, rotated by a per-shard counter (each read starts one replica further), with replicas that failed in the last 5 s or missed 3 heartbeats moved to the end.
2. It sends the read to the first R = 2 in parallel (a thread pool of 64; each pool thread has its own keep-alive connections).
3. A replica answers with a version even when it does not have the key: `{"found": false, "version": 0}` for a key never written, the tombstone's version for a deleted key, the table's floor for a key of a dropped table.
4. If a replica fails, the next one in the order is asked. If after 50 ms (`--hedge-ms`) fewer than 2 have answered, the next one is asked too. The first 2 answers are used.
5. The answer with the highest version wins. If it is a tombstone or "not found", the client gets `404`.
6. Fewer than 2 answers in total: `503 QUORUM_NOT_REACHED`. The coordinator never answers from one replica.

`HEAD` (EXISTS) works the same way. A partition query asks 2 replicas for every cell of the partition (tombstones included), keeps the newest version of each sort key, drops what is older than the newest floor, sorts by sort key and applies the limit.

## Follower synchronisation

- Fetch: `GET <leader>/internal/replication/log?shard=shard-b&follower=shard-b-2&after=<last>&log_id=<id>&wait=5`. The leader holds it until it has an entry after `after` or 5 s pass, then returns up to 500 entries.
- Before serving, the leader checks: the shard is its own; the follower ID is `<shard>-2` or `<shard>-3` (`<shard>-1` … `<shard>-N` other than its own); and if the follower has entries, its log ID equals the leader's and its position is not past the leader's last entry. A failed check is `400` or `409 LOG_MISMATCH`, nothing is copied and the request does not count as a confirmation.
- A follower appends a batch with one fsync, then applies it. Errors: retry after 0.5 s, doubling up to 5 s, forever.
- Restart: the follower replays its log and continues with `after=<its last version>`, so it receives exactly the missed range. `entries_received` in its status counts what it received since start, which shows that.
- Empty follower (new disk, or a follower whose data was removed): it asks the leader for its last version, takes the leader's log ID with the first batch, and registers with the coordinator only after it has stored that many entries. Until then it is not asked for reads, and it answers `503 REPLICA_NOT_READY` if asked.

## Registration and status

Every replica sends `POST /cluster/shards {"shard_id", "replica_id", "role", "url", "tables", "status"}` at start (after catching up, for an empty follower) and every 5 s. The coordinator:

- accepts replica IDs `<shard_id>-1` … `<shard_id>-N` only, so a fourth replica cannot join (with 4 replicas, R = 2 and W = 2 would no longer overlap);
- refuses a second leader for a shard (`409 LEADER_CONFLICT`); the first one stays;
- puts a shard on the ring when its first replica registers (the ring is still built from shard IDs, so replicas do not change key placement);
- marks a replica `stale` after 3 missed heartbeats; it stays registered and is asked last;
- keeps nothing on disk about replicas: after a coordinator restart they are back within one heartbeat.

`status` contains the replica's last version, log ID and size, reads served, entries received, and for a leader each follower's confirmed position and lag. `GET /cluster/shards` and `scripts/kvctl.py status` show it.

## Failure behaviour

| What is down (in one shard) | Writes | Reads |
|---|---|---|
| nothing | work | work |
| one follower | work: the other follower confirms | work: the third replica replaces it, at most 50 ms later; then it is asked last for 5 s |
| both followers | `503 WRITE_NOT_CONFIRMED` after 1 s, outcome unknown | `503 QUORUM_NOT_REACHED` |
| the leader | `503 REPLICA_UNAVAILABLE` (no failover in M3) | work, from the two followers |
| leader and a follower | `503` | `503` |
| the coordinator | everything fails (single coordinator, as in M2) | |

The other shard is never affected. A restarted node: replicas replay their logs; the coordinator reloads the catalog from disk, and replicas register again.

**Lost disks** (a volume is deleted only when its instance is terminated, which in this stack happens only if CloudFormation replaces the instance):

| What was lost | What happens | Recovery |
|---|---|---|
| a follower's log | it copies the whole log from the leader, then registers | automatic |
| the leader's log | it starts a new history with a new log ID; the followers are refused (`LOG_MISMATCH`), so writes answer `503`; reads still return the followers' data | not automated in M3: make a follower the leader (tags `KvReplicaRole`, `KvLeaderUrl`) and the old leader a follower; M4 handles failover |
| all three logs | an empty shard | none |

## Consistency

- **Single key, all replicas up**: writes to a shard are ordered by its leader's log; every replica applies the same entries in the same order. A read returns the newest of two answers; since every acknowledged write is on 2 of 3 replicas and every read asks 2 of 3, the read sees the latest acknowledged write.
- **Not monotonic**: the leader applies an entry before it is confirmed, and it answers reads. A read that includes the leader can return a write that is not acknowledged yet (or one that ended in `503 WRITE_NOT_CONFIRMED`); the next read may ask two followers that do not have it yet and return the previous value. This lasts until a follower stores the entry: normally one round trip, at most until a follower is reachable again. The entry is never taken back (no failover, no truncation), so the newer value does not disappear. Fixing it would mean the leader answers reads only up to the version W replicas have, which changes the measured write path; noted for M4.
- **CP**: when a shard cannot reach a quorum, it refuses (writes after 1 s, reads at once) instead of answering from fewer replicas. Example: shard-a's leader is cut off from both followers. Writes to shard-a fail with `503`; reads still work from the two followers and return every acknowledged write. The system does not choose AP anywhere; R + W ≤ N is refused at start unless `--allow-weak-quorum` is given for an experiment (a test shows the stale read it allows).
- **Staleness bound**: a follower is behind its leader by the entries in flight, which `follower_lag` shows. A quorum read is never older than the latest acknowledged write; an individual follower can be arbitrarily old while it is down, and catches up when it is back.

## Anti-entropy (optional task)

Each replica keeps every key in one of 256 buckets by hash, with its version and whether it is a tombstone, and caches a hash per bucket (recomputed only for buckets changed since the last request). The buckets are the leaves of a binary Merkle tree of depth 8; the root also covers the dropped-table floors. `GET /cluster/shards/{id}/divergence` compares each follower with the leader from the root down, asking only for children of nodes that differ, and lists the keys of differing buckets. Two equal replicas: 2 requests. One differing key: at most 2 requests per level plus 2 for the bucket. The comparison does not read the log. Writes in flight show as differences, so it is run when no writes are running, or twice.

## Packaging and boot

As in M2 (ADR 0007, 0008): static user data in the launch template reads instance tags and installs the release named by `KvVersion`. New tags: `KvReplicaId`, `KvReplicaRole`, `KvLeaderUrl` (followers: the leader's private IP and port), `KvReplicationFactor`, `KvWriteQuorum`, `KvReadQuorum`. `deploy/install.sh` starts a replica with `--data-dir /var/lib/kvstore` (systemd `StateDirectory`, on the root volume). The status file of a replica is `status/<replica-id>.json`.

## Risks / Trade-offs

- **fsync on every write, under the write lock.** Writes of one shard are serialised through one fsync each on the leader, plus one round trip and one fsync on a follower. If an fsync on gp3 takes around a millisecond (an assumption, to be measured), a leader can do at most about a thousand writes per second. M2 reached about 700 inserts per second per shard in the load phase (1 404 ops/s over two shards) and about 380 writes per second per shard in the run phase, so the load phase is where the lock would show first. Group commit (several writes per fsync) is the next step if the benchmark shows the lock as the limit.
- **Instance budget.** 8 of 9 instances; a template change that replaces instances cannot be done in place (it would need up to 16), and a replaced replica loses its log. Every template change is previewed with a change set (ADR 0012).
- **Memory.** A replica keeps its shard's records and the last 10 000 log entries in memory. 100 000 records of about 1 KB split over two shards is about 50 000 per replica, about 100 MB in CPython, within 1 GiB.
- **Start-up time grows with the log.** Replaying a few hundred thousand lines takes seconds; there is no snapshot in M3.
- **No failover.** A leader outage stops writes of its shard until it is back.
- **Coordinator still single.** Unchanged from M2; quorum reads add one more request per read on it.
