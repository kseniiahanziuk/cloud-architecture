# M3: control questions, answered for this system

Short answers tied to this implementation, for preparing the defense. Every number marked *measured* must come from `bench/results.md` or `docs/m3/aws_checks.md` after the AWS run; until then it is a prediction.

## Benefits and drawbacks of replicating shards

Benefits here: a record survives the loss of one replica's process, instance or disk (it is on 2 of 3 disks before the client gets `200`); reads are spread over three machines instead of one; a shard keeps serving with one replica down; a restarted node comes back with its data (the M2 shard came back empty).

Drawbacks here: three times the instances and disk; every write pays two fsyncs and a network round trip more than in M2; the leader serialises writes of its shard; reads cost two requests instead of one; new failure modes (a follower behind, a leader that lost its log, writes with an unknown outcome); more to operate (status, lag, divergence).

## R/W quorum math, and why R + W > N gives consistent reads

An acknowledged write is on a set of W replicas; a read asks a set of R replicas. If R + W > N, the two sets cannot be disjoint (together they would need more than N distinct replicas), so at least one replica asked has the write. Every answer carries the version (the log position, ADR 0011), and the coordinator returns the highest, so the read returns that write or a newer one. Here N = 3, W = 2, R = 2: 4 > 3. `Quorum.test_overlap_holds_for_every_choice_of_replicas` enumerates all pairs. With W = 1, R = 2 (3 = N) the leader alone can acknowledge, and a read of the two followers misses it; `WeakQuorum.test_stale_read_possible_with_r1_w1` shows a stale read with R = W = 1.

## Leader-based vs leaderless replication

Leader-based (this system): one node orders all writes of a shard, so versions are simple counters and there are no write conflicts; followers apply entries without checks. Costs: the leader is a bottleneck for writes and a single point of failure for writes until failover exists (not in M3).

Leaderless (Dynamo, Cassandra): any replica takes writes; the client or coordinator writes to W and reads from R; availability for writes survives any N − W failures. Costs: concurrent writes to one key on different replicas conflict, so versions need vector clocks or timestamps and a merge rule (M4 topic), plus read repair, hinted handoff and anti-entropy.

Prefer leader-based when writes must be ordered and conflicts are unacceptable or rare and write availability during a leader outage can be traded away; leaderless when writes must always be accepted (shopping cart, metrics) and the data tolerates merges.

## Role of the append-only event log

It is the single order of a shard's writes (versions are positions in it), the durable record a replica rebuilds from after any restart, the replication stream followers copy, and the catch-up source: a follower that was down asks for "everything after 4 812". Append-only makes the durable write one sequential append with one fsync, and makes a torn write detectable (only the last line can be incomplete; the checksum shows it).

## Write-ack strategies: sync vs async followers, tail latency and durability

- Async (W = 1): latency = leader fsync only, but an acknowledged write exists on one disk until a follower copies it; losing the leader then loses it.
- Fully sync (W = N = 3): durable on all replicas, but every write waits for the slowest follower, so its p99 is the p99 of the slowest of two followers, and one follower down stops writes.
- Semi-sync (W = 2, this system): waits for the faster of two followers. The tail is the faster follower's tail, which is lower than the slower one's; one follower down changes nothing for writes. Both followers down: writes fail after the 1 s ack timeout.

## Failure modes that cause temporary inconsistency, and how staleness is bounded

- A follower is behind by the entries in flight (normally one round trip), longer if it was down or cannot reach the leader. Bounded for clients: a quorum read never returns anything older than the latest acknowledged write, whatever a single follower holds.
- The leader applied an entry that no follower has yet: a read including the leader sees it, the next read of two followers may not (non-monotonic reads, design.md). Lasts until a follower stores it.
- A write answered `503 WRITE_NOT_CONFIRMED` is in the leader's log and appears once a follower is reachable.
- A replica that lost its disk: a follower copies everything again before it registers; a leader starts a new history and is refused by its followers (`LOG_MISMATCH`), which stops writes but never mixes histories.
- `lag` per follower in `kvctl.py status` and the divergence check make these visible.

## When is the system CP and when AP?

CP in every case it can choose: a shard that cannot reach W replicas refuses writes (`503` after 1 s) and one that cannot reach R replicas refuses reads, instead of answering from fewer. Concrete scenario: the leader of shard-a is partitioned from both followers. Writes to shard-a fail; reads of shard-a still succeed from the two followers and return every acknowledged write; shard-b is unaffected. Settings that would make reads AP (R + W ≤ N) are refused at start.

## How did p99 change after replication, and why exactly?

To be answered from `bench/results.md` (*measured*). What to look for: UPDATE and INSERT p99 should grow by about the leader's fsync plus one leader–follower round trip plus the follower's fsync, and by queueing behind the per-shard write lock; READ p99 should grow by the wait for the slower of two parallel answers and the thread-pool handoff in the coordinator. Compare CPU on the coordinator (it now sends two requests per read) and on the leaders to say which one limits throughput.
