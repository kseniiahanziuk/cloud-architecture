# ADR 0017: Record versions and Last-Write-Wins

## Context

M4 asks for versioning of records (vector clocks or timestamps) and a Last-Write-Wins (LWW) conflict resolution strategy. What M3 already has (ADR 0011):

- One leader per shard orders every write of the shard. A record's version is the position of its last write in the shard's log, and quorum reads return the answer with the highest version.
- So inside the store, two writes to one key never race: the leader applies them one after another. There is no second writer whose copy could conflict.

Where conflicts still come from:

- **Clients.** Two clients update the same record from data they read earlier, and their requests reach the leader in the opposite order from the one in which the users acted (a slow mobile network, a retry, an offline queue). Arrival order says the older intent wins.
- **The future of this design.** M5 moves keys between shards while the old shard still serves; a leader failover would give one key two writers. A versioning scheme that only works because there is one writer would have to be replaced then.

Clocks: the nodes use NTP (Amazon Time Sync), which can step the clock back. Clients' clocks are unknown.

## Options considered

**What a version is**

- *Log position only (M3):* a total order per shard, but it is arrival order, and it means nothing outside the shard. Kept, but not as the LWW clock.
- *Wall-clock timestamp from the leader:* close to real time, but a step back of the clock lets a later write get a smaller timestamp and lose. Rejected alone.
- *Vector clock per record:* shows whether two copies are concurrent. With one fixed leader per shard every vector has a single entry, so it carries no more information than a counter, and LWW then discards one of two concurrent copies anyway. Rejected for M4; it becomes useful with more than one writer per key.
- *Hybrid logical clock (HLC) from the leader, or a timestamp from the client (chosen):* `[milliseconds, counter]`, close to the wall clock, never going back, with the counter breaking ties inside one millisecond. A client that knows when its user acted can send that time instead.

**Where LWW is decided**

- *At read time, merging replica answers by timestamp:* breaks table drops. A replica that has not seen a drop still has the old record with a high timestamp, and the drop has no timestamp per key. Rejected.
- *At the leader, before the write enters the log (chosen):* the leader compares the write's timestamp with the stored copy's, under the write lock. A write that is not newer never reaches the log. For every key, log order and timestamp order are then the same, and quorum reads keep merging by version, which still handles drops.

**What a losing write gets back**

- *An error (409):* LWW is not an error; a retry would lose again. Rejected.
- *Silent success:* the client cannot tell that its value is not the stored one. Rejected.
- *200 with `X-Kv-Conflict: lost` and the winning copy (chosen).*

## Decision

- Every log entry and every stored copy has `ts = [milliseconds, counter]`. Entries from M3 logs have none and count as `[0, 0]`, so the M4 deploy keeps the M3 data.
- A write may carry `X-Kv-Timestamp: <milliseconds>`. It wins only if `(ms, 0)` is greater than the stored copy's timestamp; equal loses (the stored copy stays). A timestamp more than 60 s ahead of the leader's clock is refused (`400 TIMESTAMP_IN_FUTURE`), so one wrong client clock cannot freeze a key for years. Agents may not send it (ADR 0015).
- A write without the header gets the leader's HLC. If that is not above the stored timestamp (the stored copy came with a client timestamp slightly ahead), it gets `stored + 1` in the counter. Writes without a timestamp therefore always apply, in arrival order, as in M3.
- Deletes are tombstones with a timestamp, so an older write cannot bring a deleted record back.
- The leader's HLC starts from the highest timestamp in its log, so a restart with a clock that is behind cannot issue smaller timestamps.
- Answers carry `X-Kv-Version` (log position, as in M3) and `X-Kv-Timestamp: <ms>.<counter>`. A losing write gets `200`, `X-Kv-Conflict: lost`, and a body with the winner, its version and timestamp; nothing is logged.
- The optional alternative strategy (a merge function or client-side resolution) is not implemented.

## Consequences

- Two writers sending timestamps get the value of the later timestamp, whatever the order of arrival. `kvctl.py lww` and `LwwOverHttp.test_out_of_order_writers` show it.
- LWW loses data by design: the losing write is discarded, not merged. The answer tells the client, so it can read the winner and retry if it must.
- Without client timestamps, behaviour is the same as in M3 (arrival order).
- A client whose clock is up to 60 s fast can make its writes win over correct clients for up to that long. That is the price of trusting client time; clients that do not need it should not send the header.
- With one leader per shard, true concurrency inside the store does not exist yet, so vector clocks would add bytes without changing a single outcome. If M5 or a failover adds a second writer for a key, the timestamps still order the copies, but concurrent writes will not be detected, only resolved by LWW.
- Each entry is about 20 bytes larger.

## Where it lives

- `capstone-m4/app/kvstore/storage.py`: `HLC`, `plan_write` (`_client_ts`, `_write_ts`, `_lost`), `Cell.ts`, `Storage.max_ts`
- `capstone-m4/app/kvstore/replica.py`: the leader's HLC, restored from the log
- `capstone-m4/app/kvstore/coordinator.py`: `X-Kv-Timestamp` in and out, `_lost`
- `capstone-m4/app/kvstore/quorum.py`: why merging still uses the version

## To verify

- `tests/test_m4.py`: `HybridLogicalClock`, `LastWriteWins`, `LwwOverHttp`
- On AWS, from the bench host: `kvctl.py lww demo k-lww` prints `the later timestamp won` (`docs/m4/aws_checks.md`, check 7)
