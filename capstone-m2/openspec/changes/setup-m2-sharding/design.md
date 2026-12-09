# Design

## Context

See `proposal.md`. Decisions with alternatives are in ADRs 0004 to 0008; this document describes how the pieces fit together and how the system behaves when things go wrong.

## Goals / Non-Goals

**Goals**

- Every record operation reaches exactly one shard, chosen by the ring, for both reads and writes.
- Shards join by registering themselves; nothing about shard addresses is hard-coded in the coordinator.
- The same code runs in single-node mode (no shards) and sharded mode, so the API can be shown before and after sharding.
- One push to `main` deploys infrastructure and application; the pipeline proves the rollout without reaching into the VPC.
- A YCSB baseline that M3 and M5 can be compared against under the same conditions.

**Non-Goals**

- Durability, replication, rebalancing, authentication (see proposal, Out of scope).

## Topology

```
                     no inbound from the internet
 ┌──────────── VPC 10.20.0.0/16 (capstone-network, M1) ──────────────────────────┐
 │ public A  10.20.0.0/24   bench host (t3.small) ── Session Manager, dnf, YCSB  │
 │                                │ :8080                                        │
 │ private A 10.20.10.0/24  coordinator (t3.micro) :8080                         │
 │                           │ :8081            │ :8081                          │
 │ private A                shard-a (t3.micro)  │                                │
 │ private B 10.20.11.0/24                     shard-b (t3.micro)                │
 │                                                                               │
 │ private route table: local + S3 gateway endpoint ──────────────────────────────┼─► S3: capstone-artifacts-<acct>
 └───────────────────────────────────────────────────────────────────────────────┘      releases/<sha>/, status/
 GitHub Actions ──► CloudFormation: capstone-network, capstone-artifacts, capstone-app; S3 upload; EC2 reboot
```

Security groups: the coordinator accepts 8080 from the bench host and from the shards (heartbeats); the shards accept 8081 from the coordinator only; the bench host accepts nothing. All allow outbound traffic.

## Components

| Module | Responsibility |
|---|---|
| `tables.py` | table definitions and key validation, canonical form, `routing_key` (ADR 0006); `Catalog`, the coordinator's tables, written to a JSON file on change |
| `ring.py` | `hash64`, immutable `HashRing` (ADR 0005); `ShardRegistry`: registered shards, heartbeat times, ring rebuilt on change |
| `storage.py` | in-memory store (table → partition key → sort key → item, one lock per store) and `apply`, the eight operations; used by single mode and by shards, so both behave the same |
| `client.py` | coordinator → shard HTTP client, one keep-alive connection per shard per thread |
| `coordinator.py` | public API; validates, routes, forwards or applies locally |
| `shard.py` | internal API; registration and heartbeat thread |
| `httpserver.py` | error types with their HTTP codes; routing table, JSON request and response handling |

## Request flow (sharded mode)

1. Client: `PUT /tables/usertable/items/user42` with `{"attributes": {...}}`.
2. Coordinator: table exists in the catalog; key has the declared type; canonical form `user42`.
3. `routing_key = b"usertable\x00user42"`, `hash64` → position; `bisect` → `shard-b`.
4. `POST http://<shard-b>:8081/internal/put` with `{"table", "pk", "sk", "attributes", "if_not_exists"}` on a reused connection.
5. Shard applies the operation under its store lock and answers `{"created": true, "item": {...}}`.
6. Coordinator maps it to `201` and returns the item.

Reads follow the same path with `get`. `HEAD` uses `exists`. Table creation touches only the coordinator's catalog; shards create a table's namespace lazily on first write. Table deletion sends `drop_table` to every registered shard and removes the definition only if all of them succeeded.

## Shard registration

- A shard starts with `--shard-id`, `--advertise-url` (its private IP and port, from instance metadata) and `--coordinator-url` (from its tag).
- It sends `POST /cluster/shards {"shard_id", "url"}` until the coordinator answers, then repeats every 5 seconds. The first registration of an ID returns `201` and rebuilds the ring; repeats return `200` and only refresh `last_seen` (and the URL, if it changed).
- The coordinator does not persist the shard list. After a coordinator restart the shards are back on the ring within one heartbeat interval.
- A shard is shown as `stale` if no heartbeat arrived for 3 intervals. It is not removed from the ring automatically: removing it would send its keys to the other shard, where they do not exist, and writes made there would be lost or conflict when it returns. Removal is an explicit `DELETE /cluster/shards/{id}`.

## Failure behaviour

| Failure | What the client sees | Why |
|---|---|---|
| A shard is down | `503 SHARD_UNAVAILABLE` for keys it owns (after a 1 s connect timeout); other keys work | no copies exist; refusing is better than answering wrongly |
| Shard restarted | its records are gone; reads give `404` | in-memory store, durability is M3 |
| Coordinator down | everything fails | single coordinator; see scaling below |
| Coordinator restarted | table catalog reloaded from disk, shards re-register within 5 s, `503 NO_SHARDS` until the first one does | |
| No shard registered yet | `503 NO_SHARDS` | |
| Stale keep-alive connection | one retry on a new connection, only if the old connection had been used before | otherwise a closed idle connection would fail a request |

The retry in the last row can apply a request twice if the shard processed it and the connection broke before the answer arrived. For `put` and `update` that is harmless (same values). For `delete` the second attempt returns `404` although the delete happened. This is accepted for M2 and noted for M3, where request IDs would fix it.

## Consistency

Each key has exactly one copy, on one shard, and the shard applies operations on its store one at a time under a lock. So for a single key, each operation takes effect at one point between its request and its response, and every read sees the latest completed write: single-key operations are linearizable while the ring does not change. There are no multi-key operations or transactions, so serializability of multi-key work does not arise. Two things break the single-key guarantee: a ring change (a key's owner changes, and the new owner does not have it), and the retry case above.

## Is the coordinator a bottleneck?

Yes, by design in M2: every request passes through one `t3.micro`, which also does JSON parsing twice (client request and shard response). Ways to scale it, none built in M2:

- The coordinator holds little state (catalog and ring), so several coordinators can run behind a load balancer, if they share the catalog (a file in S3 or a small table) and every shard heartbeats to all of them. The ring is deterministic, so they compute the same placement.
- Clients can fetch the ring (`GET /cluster/ring`) and call shards directly, the way Cassandra drivers do token-aware routing; the coordinator then only serves membership.
- Vertical: a larger instance, or several worker processes on one instance.

## Packaging and boot

Every node boots the same way (static user data in the launch template):

1. `kvstore-bootstrap.service` reads the instance tags `KvRole`, `KvVersion`, `KvBucket`, `KvShardId`, `KvCoordinatorUrl`, `KvVnodes` from instance metadata.
2. Downloads `s3://<bucket>/releases/<version>/release.tar.gz` (retries for 10 minutes), unpacks it to `/opt/kvstore/releases/<version>`, points `/opt/kvstore/current` at it.
3. Runs `deploy/install.sh` from the release, which writes the systemd units for the node's role and starts `kvstore-node.service` and the status timer. The bench host installs Java instead of starting a node.

## Implementation notes

- The HTTP server writes the response headers and body in one `send`, and both server and client set `TCP_NODELAY`. With two writes per response, Nagle's algorithm and delayed ACKs added about 40 ms to every request on a keep-alive connection: in the first local test run, 400 requests on one connection took 17.6 s; after the change, 0.3 s.
- Stopping a server also shuts down its open keep-alive connections. Without that, a "stopped" shard in the tests went on answering on connections it had already accepted.

## Risks / Trade-offs

- Learner Lab may stop instances at the end of a session. Private IPs survive stop and start, so the shards' coordinator URL stays valid, but all shard data is lost. Mitigation: the benchmark always loads its data in the same session it runs.
- `InstanceMetadataTags` and the reboot permissions are assumptions until the first deploy (ADR 0008, To verify).
- CI runs a short YCSB load and run (1,000 records) through the binding against a local coordinator; the benchmark itself runs only on AWS.
- The AMI is pinned at stack creation (`AmiId`), because the SSM public parameter would be re-resolved on every update and a new AMI ID replaces every instance. Upgrading the AMI is an explicit change.
