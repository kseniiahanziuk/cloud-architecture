# ADR 0010: Replica synchronisation mechanism

## Context

Each shard has a leader and two followers (ADR 0009). Every write must end up on all three in the same order, be acknowledged after W = 2 have stored it, and a follower that was down must catch up with only the part it missed. The leader is a Python 3.9 process with the standard library (ADR 0007); the followers are in private subnets with no internet access, so a message broker would have to run on one of our own instances.

Four questions: who copies a write; who starts each transfer; how a follower learns there is something new; how the leader learns that a follower has stored an entry.

## Options considered

**Who copies**

- *The coordinator sends each write to all three replicas.* No single order: two concurrent writes to one key can reach two replicas in different orders, and a replica that was down misses writes with nothing to replay them from.
- *The leader, through its log (ADR 0011).* One order, set once; the log is also what a lagging follower reads.
- *A broker (Kafka, RabbitMQ) between leader and followers.* Gives ordering and retention, but needs its own instance (9 of 9) with more memory than a `t3.micro` has for Kafka, and software the private subnets cannot download. The log file gives the same ordering and replay for this size.

**Push or pull**

- *Push: the leader sends new entries to each follower.* The leader needs a queue and a retry loop per follower, and a separate path to send a returning follower everything it missed.
- *Pull: each follower asks for the entries after its own last one.* One loop serves normal replication and catch-up; the follower decides where it resumes, from its own log.

**How a follower waits**

- *Short polling every few milliseconds.* Either many empty requests or a delay on every write.
- *A streaming connection (WebSocket, gRPC).* A second protocol next to the REST/JSON API, written by hand on `http.server`.
- *Long polling.* The leader holds the fetch until an entry exists after the requested position, or a few seconds pass. An entry is on its way to the followers as soon as it is written, and an idle shard sends one request per follower every 5 s.

**How the leader learns an entry is stored**

- *A separate acknowledgement request per entry or batch.* One more request on the write path.
- *The position in the next fetch.* A follower stores a batch (fsync), applies it, and asks for "after 57"; that request says 57 is on its disk. No extra request.

**When the leader answers the client**

- *Right after its own fsync (asynchronous followers).* That is W = 1, rejected in ADR 0009: an acknowledged write is lost if the leader's disk is.
- *After every follower (synchronous).* W = 3; one slow follower slows every write, and one follower down stops all writes.
- *After W − 1 = 1 follower (semi-synchronous).* Matches ADR 0009.

## Decision

- The **leader** copies writes through its log. Followers **pull** with **long polling**: `GET /internal/replication/log?shard=&follower=&after=&log_id=&wait=5`, up to 500 entries per answer.
- A follower appends each batch to its log with one fsync, applies it, and **acknowledges with its next fetch's position**. The leader records each follower's position.
- The leader answers a write after **W − 1 followers** have confirmed it. If that takes longer than **1 s** (`--ack-timeout`), it answers `503 WRITE_NOT_CONFIRMED` with the version; the entry stays in its log (outcome unknown). The coordinator's own timeout (3 s) is longer, so the client gets the leader's answer.
- **Catch-up after a restart** is the same request: the follower replays its own log, then asks for what comes after its last entry.
- **Different histories are refused.** A follower with entries sends its log ID (ADR 0011); the leader answers `409 LOG_MISMATCH`, copies nothing and does not count the request as a confirmation when the ID differs or the position is past its last entry. The leader also accepts only follower IDs `<shard>-1` … `<shard>-N` other than its own, so a mistyped or foreign follower cannot confirm writes.
- **An empty follower registers only after catching up.** It asks the leader for its last version, copies up to it, and only then registers with the coordinator, so it is never asked for reads while it lacks acknowledged writes.
- **No failover.** Roles come from instance tags. While a leader is down, followers retry (0.5 s doubling to 5 s) and their shard refuses writes; reads continue.

## Consequences

- One mechanism for replication and catch-up; `entries_received` in a follower's status shows that a restart received exactly the missed range.
- Every acknowledged write costs one leader–follower round trip plus a follower fsync, on top of the leader's fsync. One follower down does not slow writes; both down makes every write of that shard wait 1 s and fail.
- The leader holds at most two waiting HTTP requests (one thread each in `ThreadingHTTPServer`).
- Lag is visible without extra requests: the leader knows each follower's confirmed position, and the heartbeat carries it to `GET /cluster/shards`.
- A `503 WRITE_NOT_CONFIRMED` write may appear later. Clients (and YCSB, which counts it as an error) must treat it as "maybe written".
- A leader that lost its log cannot take its followers back on a new history; recovery is manual in M3 (design.md, "Lost disks").

## Where it lives

- `capstone-m3/app/kvstore/replica.py`: `write`, `wait_for_followers`, `fetch` (leader); `follow_once`, `_follow_loop`, `_check_ready` (follower)
- `capstone-m3/app/tests/test_http.py`, class `Replication`

## To verify

- On AWS: stop one follower, write, start it; its `entries_received` equals the number of writes its shard received meanwhile (guide, check 6).
- On AWS: stop both followers of a shard; a write to that shard answers `503 WRITE_NOT_CONFIRMED` after about 1 s.
