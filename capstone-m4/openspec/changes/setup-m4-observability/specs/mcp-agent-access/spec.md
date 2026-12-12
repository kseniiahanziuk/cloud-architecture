## ADDED Requirements

### Requirement: MCP server with four tools
An MCP server SHALL speak MCP over stdio and offer exactly `exists_record`, `read_record`, `create_record` and `delete_record`, each for one record identified by table, partition key and optional sort key, with JSON Schema inputs; read tools marked read-only and delete marked destructive. Tool failures SHALL be returned as tool results with `isError: true` and the store's error code.

#### Scenario: Tool list
- **WHEN** a client sends `tools/list`
- **THEN** it receives the four tools and no other

#### Scenario: Create never overwrites
- **WHEN** an agent calls `create_record` for a key that exists
- **THEN** the result is an error `ITEM_EXISTS` and the stored record is unchanged

### Requirement: Agent requests are checked by the store
The coordinator SHALL treat requests with `X-Agent-Key` as agent requests and SHALL answer `401` unless the key's SHA-256 equals the configured hash, and `403` unless the request is EXISTS, READ, CREATE or DELETE of one item, or describing a table, on a table open to agents. Agent PUTs SHALL be create-only. Agents SHALL NOT send `X-Kv-Timestamp`.

#### Scenario: Wrong key
- **WHEN** an agent request carries a wrong key
- **THEN** the answer is `401 AGENT_KEY_INVALID` and nothing is read or written

#### Scenario: Table not allowed
- **WHEN** an agent reads from `usertable`
- **THEN** the answer is `403 TABLE_NOT_ALLOWED`

#### Scenario: Update, list or admin
- **WHEN** an agent sends PATCH on an item, a partition query, `GET /tables`, `POST /tables` or any `/cluster/*` request
- **THEN** the answer is `403 AGENT_FORBIDDEN`

### Requirement: Agent gateway
The bench host SHALL run a gateway on port 8090 that forwards only describe-table and item HEAD/GET/PUT/DELETE requests to the coordinator, refuses requests without `X-Agent-Key` before forwarding, limits bodies to 16 KiB and the rate, and is reachable only from the stack parameter `AgentCidr`.

#### Scenario: No key
- **WHEN** a request without `X-Agent-Key` reaches the gateway
- **THEN** the gateway answers `401` and the coordinator receives nothing

### Requirement: Key handling
The agent key SHALL be stored only in SSM Parameter Store (`/capstone/agent-key`, SecureString) and in the MCP client's settings; nodes SHALL receive only its SHA-256. Neither the key nor record values SHALL be logged.
