## ADDED Requirements

### Requirement: Record timestamps
Every write that changes a record SHALL get a Last-Write-Wins timestamp `[milliseconds, counter]`: the client's `X-Kv-Timestamp` when given, otherwise the leader's hybrid logical clock. Answers SHALL carry `X-Kv-Timestamp: <ms>.<counter>` next to `X-Kv-Version`. Log entries without a timestamp (written by M3) SHALL count as `[0, 0]`.

#### Scenario: Clock never goes back
- **WHEN** the leader's wall clock steps back between two writes
- **THEN** the second write still gets a larger timestamp

#### Scenario: Leader restart
- **WHEN** a leader restarts after storing a write with a timestamp ahead of its clock
- **THEN** its clock starts at or above that timestamp

### Requirement: Last-Write-Wins at the leader
The leader SHALL let a write with a client timestamp change a record only if the timestamp is greater than the stored copy's (a tombstone included). Otherwise the write SHALL change nothing, SHALL NOT be logged, and SHALL be answered `200` with `X-Kv-Conflict: lost` and the winning copy. A client timestamp more than 60 s ahead of the leader's clock SHALL be refused with `400 TIMESTAMP_IN_FUTURE`. A write without a client timestamp SHALL always apply.

#### Scenario: Out-of-order writers
- **WHEN** a write with timestamp T arrives and then a write with T − 5 s to the same key
- **THEN** the second answer is `200` with `X-Kv-Conflict: lost`, and reads return the value written with T

#### Scenario: Delete wins over an older write
- **WHEN** a record is deleted with timestamp T and then written with T − 1
- **THEN** the write loses and the record stays deleted
