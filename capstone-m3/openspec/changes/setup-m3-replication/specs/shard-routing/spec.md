## MODIFIED Requirements

### Requirement: Sharded writes and reads
In `sharded` mode the coordinator SHALL send every write to the leader of the shard that owns the key, and every read to a quorum of that shard's replicas (`shard-replication`). No request SHALL go to another shard.

#### Scenario: Data lands on the owning shard
- **WHEN** 600 items are written through the coordinator
- **THEN** each item is stored on every replica of the shard returned by `GET /cluster/route` and on no replica of the other shard

#### Scenario: Writes go to the leader only
- **WHEN** an item is written
- **THEN** the coordinator sends exactly one write request, to the leader of the owning shard

### Requirement: Shard registration
Replicas SHALL register with the coordinator with shard ID, replica ID, role and URL at start and re-register at a fixed interval with their replication status; registration SHALL be idempotent. A registration without replica ID and role SHALL be treated as replica `<shard_id>-1`, the leader.

#### Scenario: Heartbeat
- **WHEN** a registered replica registers again
- **THEN** the response is `200`, its last-seen time and status are updated and the ring is unchanged

#### Scenario: Coordinator restart
- **WHEN** the coordinator restarts while replicas keep running
- **THEN** all replicas are registered again within two heartbeat intervals

### Requirement: Unavailable shard
The coordinator SHALL NOT reroute a key to another shard when its own shard cannot serve it.

#### Scenario: No leader
- **WHEN** a shard has no registered leader and a write arrives
- **THEN** the response is `503 NO_LEADER`

#### Scenario: Leader down
- **WHEN** the leader does not accept connections
- **THEN** writes of its keys return `503` naming the replica, reads of its keys still succeed, and keys of the other shard are unaffected
