# ADR 0004: API protocol and format

## Context

Milestone 2 needs an API for registering a table definition and for CRUD on records (EXISTS, CREATE, READ, DELETE, plus UPDATE because YCSB issues it), and an API through which shards register with the coordinator. Three kinds of clients call it:

- people, during the demo and the defense, from a shell on the benchmark host (`curl`);
- the YCSB binding, which is Java;
- the coordinator itself, forwarding to shards.

Shards and the coordinator run in private subnets without internet access, so whatever library the protocol needs must already be on the node or come from S3 (ADR 0007). The milestone also asks for a written specification of the API.

## Options considered

**REST over HTTP/1.1 with JSON, described in OpenAPI 3.** Every client above has it built in: `curl`, `java.net.http.HttpClient`, Python's `http.server` and `http.client`. Readable on the wire, so a request can be shown at the defense as is. Costs: text encoding is larger and slower to parse than a binary format; HTTP/1.1 needs one connection per in-flight request.

**gRPC with Protocol Buffers.** Typed contract, binary encoding, HTTP/2 multiplexing. In Python it needs `grpcio`, a compiled extension, which would have to be shipped to the private nodes as a platform-specific wheel; the YCSB binding would need generated stubs and the protobuf runtime; `curl` cannot call it, so demos need `grpcurl`. The speed gain does not matter at M2 load (a few thousand requests per second on `t3.micro`).

**GraphQL.** Suits clients that pick fields from a graph of related objects. A key-value store has one object type and lookups by key, so a resolver layer adds machinery and a single POST endpoint hides the operation in the body, which makes per-operation metrics (M4) harder.

**DynamoDB-style JSON RPC** (`POST /` with an `X-Amz-Target` header naming the operation). Close to the system we imitate, and keys with any characters fit in the body. But every operation is a POST, so HTTP semantics (idempotent PUT and DELETE, cacheable GET, HEAD for existence) are lost.

## Decision

Public API: REST over HTTP/1.1 with JSON bodies, specified in `capstone-m2/api/openapi.yaml`.

| Operation | Request | Success | Typical errors |
|---|---|---|---|
| register table | `POST /tables` | 201 | 400, 409 |
| list / describe / delete table | `GET /tables`, `GET /tables/{t}`, `DELETE /tables/{t}` | 200, 204 | 404, 503 |
| CREATE (put) | `PUT /tables/{t}/items/{pk}[/{sk}]` | 201 new, 200 replaced | 400, 404, 409 with `If-None-Match: *` |
| READ | `GET /tables/{t}/items/{pk}[/{sk}]` (`?fields=a,b`) | 200 | 404 |
| EXISTS | `HEAD /tables/{t}/items/{pk}[/{sk}]` | 200 | 404 |
| UPDATE (merge attributes) | `PATCH /tables/{t}/items/{pk}[/{sk}]` | 200 | 404 |
| DELETE | `DELETE /tables/{t}/items/{pk}[/{sk}]` | 204 | 404 |
| query one partition | `GET /tables/{t}/partitions/{pk}?limit=n` | 200 | 404 |
| shard register / heartbeat | `POST /cluster/shards` | 201 new, 200 known | 400 |
| shards, ring, key location | `GET /cluster/shards`, `GET /cluster/ring`, `GET /cluster/route?table=&pk=` | 200 | 400 |
| health and build version | `GET /health` | 200 | |

Key values travel in the path, percent-encoded, one segment per key part. Errors use one shape: `{"error": {"code": "TABLE_NOT_FOUND", "message": "..."}}`. A shard that cannot be reached gives `503 SHARD_UNAVAILABLE` naming the shard.

Coordinator to shard: an internal RPC-style API, `POST /internal/{op}` with a JSON body (`put`, `get`, `exists`, `update`, `delete`, `query`, `drop_table`, `stats`). It is not public, so it does not need REST semantics, and one body shape for all operations keeps the forwarding code to one function. Connections are kept alive (HTTP/1.1 persistent connections) in both hops.

## Consequences

- No third-party library on any node or in the binding for the protocol itself.
- EXISTS is `HEAD`, so it returns no body; clients read the status code. This is the only operation `curl` needs `-I` for.
- Keys containing `/` must be sent as `%2F`; the server splits the raw path before decoding.
- The coordinator parses JSON once per request and the shard once more. That CPU cost is the price of readability and is visible in the M2 baseline.
- `PUT` replaces the whole item, `PATCH` merges attributes. YCSB `insert` maps to `PUT`, `update` to `PATCH`.
- The internal API is a second contract. It is documented in the same OpenAPI file under the tag `internal`.

## Where it lives

- `capstone-m2/api/openapi.yaml`
- `capstone-m2/app/kvstore/coordinator.py` (public routes), `shard.py` (internal routes), `storage.py` (`apply`: operation semantics shared by both), `httpserver.py` (server and error codes), `client.py`

## To verify

- Python `ThreadingHTTPServer` keeps connections alive under YCSB with 8 threads (no `Connection: close` in responses; checked in the integration tests). Verified on AWS 2026-12-09: the 8-thread baseline completed 400 000 operations, all `OK`, with no connection errors in the YCSB logs (`bench/raw/20261209T222758Z-workloada-r100000-o200000-t8/`).
