## ADDED Requirements

### Requirement: Replica sets
Every shard SHALL be a replica set of N = 3 replicas with fixed roles: one leader and N − 1 followers. Replica IDs SHALL be `<shard_id>-1` to `<shard_id>-N`.

#### Scenario: Registration of a replica set
- **WHEN** the leader and both followers of `shard-a` register with the coordinator
- **THEN** `GET /cluster/shards` lists `shard-a` once, with leader `shard-a-1` and three replicas in state `up`, and the ring contains `shard-a` once

#### Scenario: Second leader refused
- **WHEN** a replica registers as leader for a shard that already has a different leader
- **THEN** the coordinator answers `409 LEADER_CONFLICT` and keeps the existing leader

#### Scenario: Replica beyond N refused
- **WHEN** `shard-a-4` tries to register
- **THEN** the coordinator answers `400` and the shard keeps three replicas

### Requirement: Leader-only writes with a replication log
Only the leader SHALL accept writes. It SHALL check each write against its current state, append the result to its replication log with the next version, fsync it and apply it, one write at a time per shard.

#### Scenario: Write sent to a follower
- **WHEN** a follower receives `POST /internal/put`
- **THEN** it answers `421 NOT_LEADER` and stores nothing

#### Scenario: Versions follow the log
- **WHEN** three writes to shard-a succeed one after another
- **THEN** their `X-Kv-Version` values are consecutive and equal their line numbers in the leader's `replication.log`

#### Scenario: Rejected write uses no version
- **WHEN** an update addresses a missing item
- **THEN** the answer is `404` and the leader's last version does not change

### Requirement: Acknowledgement after W replicas
The leader SHALL answer a write only after W − 1 followers have confirmed the entry by asking for a later position; if that does not happen within the acknowledgement timeout, it SHALL answer `503 WRITE_NOT_CONFIRMED` and keep the entry in its log.

#### Scenario: Acknowledged write is on two disks
- **WHEN** a write is acknowledged
- **THEN** the item is in the log of the leader and of at least one follower

#### Scenario: One follower down
- **WHEN** one follower of a shard is stopped
- **THEN** writes to that shard are still acknowledged

#### Scenario: Both followers down
- **WHEN** both followers of a shard are stopped and a write is sent
- **THEN** the answer is `503 WRITE_NOT_CONFIRMED` with the entry's version, the entry is in the leader's log, and it reaches a follower once that follower is back

### Requirement: Follower synchronisation and resync
Followers SHALL pull the leader's log with long polling, store each batch with fsync before applying it, and after a restart ask only for entries after their last stored version. A follower that starts with an empty log SHALL register with the coordinator only after it has caught up with the leader's last version at its start.

#### Scenario: Restart receives only the missed range
- **WHEN** a follower is stopped, the leader receives k writes, and the follower starts again
- **THEN** the follower receives exactly k entries and reaches the leader's last version

#### Scenario: Empty follower
- **WHEN** a follower starts with an empty data directory while its leader has entries
- **THEN** it copies the whole log, takes the leader's log ID, and registers only after that

#### Scenario: Different history refused
- **WHEN** a follower with entries fetches with a log ID different from the leader's, or with a position past the leader's last entry
- **THEN** the leader answers `409 LOG_MISMATCH`, copies nothing and does not count the request as a confirmation

### Requirement: Quorum reads
The coordinator SHALL answer a read from R = 2 replicas of the key's shard, return the answer with the highest version, treat a tombstone or a newer table floor as "not found", and spread reads over all replicas.

#### Scenario: Lagging replica does not hide the latest write
- **WHEN** a follower missed the latest acknowledged write of a key
- **THEN** every read of that key returns the latest write

#### Scenario: Reads spread over the replicas
- **WHEN** 300 reads of one key are sent to a shard with three healthy replicas
- **THEN** each replica is asked about 200 times (each read asks 2)

#### Scenario: Replica down
- **WHEN** one replica of a shard does not answer
- **THEN** reads of that shard still succeed, without waiting for the client timeout

#### Scenario: No quorum
- **WHEN** only one replica of a shard answers
- **THEN** the read fails with `503 QUORUM_NOT_REACHED`

### Requirement: Quorum settings checked at start
Every node SHALL refuse to start unless 1 ≤ W ≤ N, 1 ≤ R ≤ N and R + W > N, except with an explicit experiment flag.

#### Scenario: Weak quorum refused
- **WHEN** a node is started with N = 3, W = 1, R = 2
- **THEN** it exits with an error naming the rule

### Requirement: Durability across restarts
A replica SHALL rebuild its records from its log at start. A damaged last line SHALL be cut off; a damaged line before the last SHALL stop the replica.

#### Scenario: Every node restarted
- **WHEN** the coordinator and all six replicas are restarted
- **THEN** every acknowledged record can be read

#### Scenario: Torn write
- **WHEN** the last line of a log is incomplete
- **THEN** the replica starts with the entries before it and continues the log after them

### Requirement: Divergence check (optional)
The coordinator SHALL compare the replicas of a shard through Merkle trees over key buckets without reading the logs.

#### Scenario: Equal replicas
- **WHEN** all replicas of a shard hold the same entries
- **THEN** `GET /cluster/shards/{id}/divergence` reports every follower equal after two requests per follower

#### Scenario: One key differs
- **WHEN** one key differs on one follower
- **THEN** the report names that key and the version on each side
