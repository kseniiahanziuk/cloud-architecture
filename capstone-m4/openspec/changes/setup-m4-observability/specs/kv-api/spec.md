## ADDED Requirements

### Requirement: Observability headers and endpoints
Every answer SHALL carry `X-Trace-Id`. Item answers SHALL carry `X-Kv-Timestamp`. Every node SHALL serve `GET /metrics`; the coordinator SHALL serve `GET /cluster/metrics`.

### Requirement: Timestamped writes
PUT, PATCH and DELETE on items SHALL accept `X-Kv-Timestamp` (integer milliseconds) and answer a lost write with `200`, `X-Kv-Conflict: lost` and a body with `conflict`, `winner`, `winner_version`, `winner_timestamp`.

### Requirement: Agent error codes
The API SHALL use `401 AGENT_KEY_INVALID`, `401 AGENT_ACCESS_DISABLED`, `403 AGENT_FORBIDDEN`, `403 TABLE_NOT_ALLOWED` for agent requests and `400 TIMESTAMP_IN_FUTURE` for timestamps too far ahead.
