## ADDED Requirements

### Requirement: Consistent hashing ring
The coordinator SHALL place shards on a ring with BLAKE2b-64 positions and a configurable number of virtual nodes per shard (default 128), and SHALL route a key to the first virtual node clockwise from the key's hash.

#### Scenario: Deterministic placement
- **WHEN** two rings are built from the same shard IDs and vnode count
- **THEN** they assign every key to the same shard

#### Scenario: Minimal movement on join
- **WHEN** a third shard joins a ring of two
- **THEN** every key that changes owner moves to the new shard, and no key moves between the two existing shards

### Requirement: Routing key
The coordinator SHALL hash the table name, a zero byte and the canonical partition key; the sort key SHALL NOT be hashed.

#### Scenario: One partition, one shard
- **WHEN** items with the same partition key and different sort keys are written
- **THEN** they are all stored on the same shard

#### Scenario: Equivalent numbers
- **WHEN** a table's partition key type is `N` and items are written with keys `10` and `10.0`
- **THEN** both address the same item

### Requirement: Sharded writes and reads
In `sharded` mode the coordinator SHALL send every record operation to the shard that owns the key, and only to it.

#### Scenario: Data lands on the owning shard
- **WHEN** 1,000 items are written through the coordinator with two shards registered
- **THEN** each item is stored on the shard returned by `GET /cluster/route` for its key and on no other shard, and both shards hold items

#### Scenario: Reads come from the owning shard
- **WHEN** an item is read through the coordinator
- **THEN** the coordinator asks only the owning shard

### Requirement: Shard registration
Shards SHALL register with the coordinator at start and re-register at a fixed interval; registration SHALL be idempotent.

#### Scenario: First registration
- **WHEN** a shard with a new ID sends `POST /cluster/shards`
- **THEN** the response is `201`, the shard appears in `GET /cluster/shards` and the ring version increases

#### Scenario: Heartbeat
- **WHEN** a registered shard registers again with the same ID
- **THEN** the response is `200`, its last-seen time is updated and the ring is unchanged

#### Scenario: Coordinator restart
- **WHEN** the coordinator restarts while shards keep running
- **THEN** all shards are registered again within two heartbeat intervals

#### Scenario: Explicit removal
- **WHEN** an operator sends `DELETE /cluster/shards/{id}`
- **THEN** the shard leaves the ring and its keys are routed to the remaining shards

### Requirement: Unavailable shard
The coordinator SHALL NOT reroute a key whose shard cannot be reached.

#### Scenario: Shard down
- **WHEN** the owning shard does not accept connections
- **THEN** the response is `503` with code `SHARD_UNAVAILABLE` naming the shard, and keys of other shards still work

#### Scenario: No shards
- **WHEN** the coordinator is in `sharded` mode and no shard is registered
- **THEN** record operations return `503` with code `NO_SHARDS`
