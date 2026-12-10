## ADDED Requirements

### Requirement: API specification
The project SHALL publish the public and internal API as an OpenAPI 3 document before the implementation is written, and the implementation SHALL follow it.

#### Scenario: Specification exists and parses
- **WHEN** `capstone-m2/api/openapi.yaml` is loaded by a YAML parser
- **THEN** it declares OpenAPI 3, and every route served by the coordinator and the shard appears in it

### Requirement: Table registration
The coordinator SHALL register a table with a name, a partition key (name and type `S` or `N`) and an optional sort key.

#### Scenario: Register a new table
- **WHEN** a client sends `POST /tables` with a valid definition for a name that is not registered
- **THEN** the response is `201` with the stored definition

#### Scenario: Register an existing name
- **WHEN** the name is already registered
- **THEN** the response is `409` with code `TABLE_EXISTS`

#### Scenario: Invalid definition
- **WHEN** the name does not match `[A-Za-z0-9_.-]{3,255}` or a key type is not `S` or `N`
- **THEN** the response is `400` with code `VALIDATION_ERROR`

#### Scenario: Catalog survives a coordinator restart
- **WHEN** the coordinator runs with a state directory and is restarted
- **THEN** previously registered tables are listed by `GET /tables`

### Requirement: Record operations
The coordinator SHALL support CREATE (`PUT`), READ (`GET`), EXISTS (`HEAD`), UPDATE (`PATCH`) and DELETE (`DELETE`) on `/tables/{t}/items/{pk}` and, for tables with a sort key, `/tables/{t}/items/{pk}/{sk}`.

#### Scenario: Create and read back
- **WHEN** a client puts an item and then reads the same key
- **THEN** the put returns `201` and the read returns `200` with the same attributes

#### Scenario: Replace
- **WHEN** a client puts an item for a key that already exists
- **THEN** the response is `200` and the item is replaced as a whole

#### Scenario: Create only if absent
- **WHEN** the put carries `If-None-Match: *` and the key exists
- **THEN** the response is `409` with code `ITEM_EXISTS` and the item is unchanged

#### Scenario: Exists
- **WHEN** a client sends `HEAD` for a key
- **THEN** the response is `200` if the item exists and `404` otherwise, with no body

#### Scenario: Partial update
- **WHEN** a client sends `PATCH` with some attributes for an existing key
- **THEN** those attributes are set, the others are kept, and the response is `200` with the whole item

#### Scenario: Delete
- **WHEN** a client deletes an existing key
- **THEN** the response is `204` and a following read returns `404`

#### Scenario: Wrong key shape
- **WHEN** the table has a sort key and the request has only a partition key, or the other way round, or an `N` key is not a number
- **THEN** the response is `400` with code `VALIDATION_ERROR`

#### Scenario: Unknown table
- **WHEN** the table is not registered
- **THEN** the response is `404` with code `TABLE_NOT_FOUND`

### Requirement: Partition query
For tables with a sort key, the coordinator SHALL return all items of one partition ordered by sort key.

#### Scenario: Ordered by numeric sort key
- **WHEN** items with sort keys 10, 2 and 33 exist in one partition of a table whose sort key type is `N` and a client sends `GET /tables/{t}/partitions/{pk}`
- **THEN** the items are returned in the order 2, 10, 33

### Requirement: Single-node mode
The coordinator SHALL serve the same API with no shards when started in `single` mode.

#### Scenario: Same behaviour without shards
- **WHEN** the coordinator runs in `single` mode
- **THEN** every record scenario above passes against it

### Requirement: Health and version
Coordinator and shards SHALL answer `GET /health` with role, build version and Python version.

#### Scenario: Version reported
- **WHEN** a node is started with `--version abc123`
- **THEN** `GET /health` returns `200` with `"version": "abc123"`
