# ADR 0011: Log structure and ordering guarantees

## Context

The leader of each shard records every write in a log that the followers copy (ADR 0010), and every replica rebuilds its records from its own copy when it starts. The task suggests Kafka, RabbitMQ or a physical file on S3, and asks to think about delivery order and versions. Decisions needed: where the log lives, what an entry holds, its format, when an entry counts as stored, how versions are assigned, how deletes are recorded, and what order clients can rely on.

The private subnets reach only S3 (ADR 0007); instances are `t3.micro` with 1 GiB of memory and an 8 GiB gp3 root volume; Learner Lab stops instances between sessions but keeps their volumes.

## Options considered

**Where the log lives**

- *Kafka or RabbitMQ.* A real log with retention and consumer offsets, but it needs its own instance (9 of 9), Kafka does not fit in 1 GiB, and neither can be installed in the private subnets without a NAT gateway.
- *An object in S3.* Reachable through the gateway endpoint and durable, but an object cannot be appended to: each write would be a new object (a PUT per write, then LIST and GET for the followers), adding tens of milliseconds and request costs to every write.
- *A file on each replica's own EBS volume.* Appending is a local write; each replica has an independent copy, so losing one volume loses one replica, not the data.

**What an entry holds**

- *The client's request ("update key 42 with b=2").* Every follower would repeat the leader's checks and could reach a different result (an update of a key it does not have yet).
- *The result (the full new item, or "deleted").* A follower applies it with no checks. Entries are bigger for partial updates (the whole item, about 1 KB in YCSB).

**Format**

- *Binary records.* Smaller and faster to parse, but unreadable without a tool.
- *One JSON line per entry with a CRC32 of the line.* Readable with `tail`; the checksum shows whether a line is complete and unchanged after a crash.

**When an entry counts as stored**

- *After `write()`.* The data is in the OS page cache; a power loss or instance stop can lose it.
- *After `fsync()`.* On the volume. This is what "durably acknowledge" means for W (ADR 0009).

**Versions**

- *Wall-clock timestamps.* Clocks of different machines differ; two writes can get timestamps out of their real order. Needed in M4 for concurrent writers, not here.
- *A counter per key.* Orders writes of one key, but a follower cannot use it as its position in the log.
- *A counter per shard: the entry's position in the shard's log.* One number serves as the version for quorum reads and as the follower's position.

**Deletes**

- *Remove the record.* One replica answers "not found" and a lagging one the old value, and the read cannot tell which is newer.
- *A tombstone with its own version.* "Deleted at 58" is newer than "value at 57". Dropping a table is recorded the same way, as a version below which every key of the table counts as absent (the table's floor).

## Decision

- An **append-only file `replication.log` on each replica's volume** (`/var/lib/kvstore`), one line per entry: `<crc32 hex> <compact JSON>`.
- An entry holds the **result**: `{"v", "op": "set", "t", "pk", "sk", "skt", "item"}`, `{"v", "op": "del", ...}` or `{"v", "op": "drop", "t"}`.
- An entry is stored **after fsync**; the leader fsyncs each write, a follower each batch.
- **Version = line number** in the shard's log, set by the leader. Writes of a shard are planned, logged and applied **one at a time** under the leader's write lock, so the log order is the order in which they took effect.
- **Deletes are tombstones**, a dropped table leaves a floor version; tombstones stay in the log and in memory.
- **Start-up**: read and check every line; a bad last line (a write cut off by a crash, never acknowledged) is cut off the file; a bad line before the last, or a version out of sequence, stops the replica (`refusing to start`).
- **Log ID**: a random ID in `replication.log.id`, created by the leader with its first entry and taken by a follower whose log is empty. Same ID means same history, so version 57 is the same write on both (used by ADR 0010 to refuse a mismatching follower). An empty log has no ID.
- **No trimming** in M3. The last 10 000 entries are also kept in memory for followers; older ones are read from the file through an index of line offsets.

**Ordering guarantees**

Guaranteed:

- every replica of a shard applies the same entries in the same order;
- writes to one key are applied in the order they were acknowledged, and a quorum read returns the latest acknowledged one (with ADR 0009);
- a delete is never undone by an older copy of the value on a lagging replica.

Not guaranteed:

- any order between keys of different shards (each shard has its own counter, and a key never moves between shards in M3);
- monotonic reads: the leader applies an entry before it is acknowledged and answers reads from it, so a read can see a write that the next read, asking two followers, does not see yet (design.md, Consistency);
- that a write answered with `503 WRITE_NOT_CONFIRMED` did not happen.

## Consequences

- Records survive reboots, deploys and the end of a lab session; the checks on AWS show it.
- Every write costs one fsync on the leader and one on a follower. The benchmark shows how much that is on gp3 compared with M2.
- The log can be read on a node with `tail` (only through the bench host is there a shell in the VPC; replica logs are not reachable by SSH, and their status is published instead).
- Start-up time grows with the log, because the whole file is replayed; at YCSB scale (a few hundred thousand entries) that is seconds.
- The log grows by about 1.1 KB per write (a YCSB item is 10 fields of 100 bytes, and an update logs the whole item). One benchmark run writes about 200 000 entries (100 000 inserts, about 100 000 updates), about 100 000 per shard, so each replica's log grows by roughly 110 MB per run. The 8 GiB root volume holds the OS too; `log_bytes` in `kvctl.py status` shows the real size.
- Writes of one shard are serialised through one lock and one fsync; if the benchmark shows that as the limit, group commit (one fsync for several waiting writes) is the next step.

## Where it lives

- `capstone-m3/app/kvstore/replog.py` (`ReplicationLog`, `encode`, `decode`)
- `capstone-m3/app/kvstore/storage.py` (`Storage.apply`, `plan_write`, `read_op`, tombstones and floors)
- `capstone-m3/app/tests/test_units.py`, classes `Versions` and `ReplicationLogFile`

## To verify

- On AWS: `log_bytes` and `last_version` in `kvctl.py status` before and after a benchmark run; the ratio is the bytes per entry.
- On AWS: reboot every node (guide, check 7); `last_version` of every replica is the same as before and every record written before can be read.
