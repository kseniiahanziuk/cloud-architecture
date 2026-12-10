## MODIFIED Requirements

### Requirement: Record versions
Every successful record operation in M3 SHALL return the record's version in the `X-Kv-Version` header: for a write, the version the write created; for a read, the version of the item returned; for EXISTS, the version of the newest answer, also when it is `404`.

#### Scenario: Version grows with writes
- **WHEN** an item is created and then replaced
- **THEN** the second `X-Kv-Version` is larger than the first, and a read returns the second

### Requirement: Error codes for replication
The API SHALL use `503` with code `WRITE_NOT_CONFIRMED` (outcome unknown, the client should read to find out), `QUORUM_NOT_REACHED`, `NO_LEADER` or `REPLICA_UNAVAILABLE` when a shard cannot reach the required replicas, and SHALL document them in `api/openapi.yaml`.

#### Scenario: Documented
- **WHEN** the routes served by the coordinator and a replica are compared with `api/openapi.yaml`
- **THEN** every route is documented
