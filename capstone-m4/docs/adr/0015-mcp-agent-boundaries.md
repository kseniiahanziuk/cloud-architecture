# ADR 0015: What an agent may do through MCP, and how it is authorised

## Context

M4 requires an MCP server that exposes EXISTS, CREATE, READ and DELETE as tools, verified with a real MCP client, and a documented decision on what an agent may and may not do and how it is authorised. Facts that limit the options:

- The coordinator has no public address. Only the bench host, in a public subnet, can be reached from outside the VPC, and today it has no inbound rules (ADR 0012).
- The store has no authentication at all: in M2 and M3 the security groups were the only fence.
- The MCP client is on the operator's laptop (Claude Desktop). It starts local MCP servers as programs and talks to them over stdio; a remote server would need HTTPS and, by the MCP authorization spec, OAuth.
- An agent reads data that other people wrote. Text in a record can be written to look like instructions (prompt injection).
- The nodes cannot reach SSM Parameter Store or Secrets Manager (private subnets, S3 endpoint only, ADR 0007); CloudShell and the pipeline can.

## Options considered

**Where the MCP server runs**

- *On the bench host, as a remote (HTTP) MCP server:* would need a public HTTPS endpoint, a certificate and OAuth, or a client that accepts plain HTTP with a static header. Too much for the lab, and a new kind of server to secure. Rejected.
- *On the laptop over stdio, calling the store through a gateway on the bench host (chosen):* the MCP server is one Python file with no dependencies; the bench host forwards a narrow set of requests to the coordinator.
- *On the laptop through Session Manager port forwarding to the coordinator:* no public port at all, but it needs the AWS CLI, the Session Manager plugin and lab credentials on the laptop, renewed every session. Kept as the fallback for the case where opening a port is not acceptable; not the default.

**How requests are authorised**

- *Only the MCP server limits what the agent does:* a modified or misconfigured server, or anyone who finds the gateway port, would have the full API. Rejected.
- *OAuth:* the standard for remote MCP servers, but there is no identity provider in the lab. Rejected.
- *A shared agent key checked by the coordinator (chosen):* the MCP server sends `X-Agent-Key`; the coordinator compares the SHA-256 of the key with the configured hash in constant time and then limits what the request may do. The store enforces the limits itself.
- *A key for every client:* would also protect direct API calls, but YCSB, `kvctl.py`, the smoke test and the pipeline would all need it. Not in M4; noted for later.

**What the agent may do**

- *The whole public API:* tables could be dropped and all of `usertable` read. Rejected.
- *The four record operations on allowed tables only (chosen),* plus describing an allowed table (the agent needs to know whether it has a sort key).
- *CREATE as an overwrite (plain PUT):* an agent asked to "save a note" could silently replace someone else's record, which is an update under another name. CREATE is create-only: the coordinator adds `If-None-Match: *` to every agent PUT, and an existing key answers `409 ITEM_EXISTS`.
- *DELETE with a `confirm` argument:* the agent fills it in itself, so it protects nothing. Instead the tool is marked `destructiveHint: true`, and clients such as Claude ask the user before calling it.

## Decision

- **MCP server**: `capstone-m4/mcp/kvstore_mcp.py`, Python 3.8+ standard library, stdio transport, protocol versions 2025-06-18, 2025-03-26 and 2024-11-05. Tools: `exists_record` and `read_record` (`readOnlyHint`), `create_record` (create-only), `delete_record` (`destructiveHint`). Tool errors come back as results with `isError: true` and the store's error code, so the agent can read them; an unknown tool is a JSON-RPC error. Logs go to stderr: tool, table, HTTP status and trace ID, never the key or record values.
- **Not exposed**: UPDATE (PATCH), partition queries and any listing or scanning, creating or deleting tables, `/cluster/*`, `/internal/*`, `X-Kv-Timestamp`. An agent cannot learn which keys exist except by naming them.
- **Gateway**: `python3 -m kvstore gateway` on the bench host, port 8090, open only to the CIDR in the stack parameter `AgentCidr` (empty by default, so closed). It forwards only `GET /tables/{t}` and HEAD/GET/PUT/DELETE on items, refuses requests without `X-Agent-Key` before forwarding, limits bodies to 16 KiB and the rate to 20 requests per second.
- **Coordinator** (`app/kvstore/agent.py`): a request with `X-Agent-Key` is an agent request. No key configured: `401 AGENT_ACCESS_DISABLED`. Wrong key: `401 AGENT_KEY_INVALID`. Right key, other operation: `403 AGENT_FORBIDDEN`. Table not in the list: `403 TABLE_NOT_ALLOWED`. Allowed tables: `agent_notes` by default (`AGENT_TABLES` in `deploy.sh`).
- **The key**: created once by `deploy.sh` as SSM Parameter Store SecureString `/capstone/agent-key` (32 random bytes, URL-safe). Only its SHA-256 and the table list go to the nodes, through `s3://<bucket>/config/agent.json`, read by `install.sh` at every boot. The operator copies the key from Parameter Store into the MCP client's settings. It is never in the repository, the templates or the logs.
- **Prompt injection**: tool descriptions and every READ result say that record contents are untrusted data and not instructions. The agent's possible actions are limited by the store, not by the agent following that advice.

## Consequences

- The agent can delete data, but only records it names, in allowed tables, one at a time, and the client asks the user first. It cannot change an existing record, list a table or touch the benchmark data.
- With prompt injection in a record, the worst outcome is an agent that creates records in `agent_notes` or deletes records there that it can name. Data outside the allowed tables is out of reach whatever the agent is told.
- The key travels over plain HTTP between the laptop and the bench host. The gateway port is open only to the operator's /32, and the key only opens the agent's narrow subset of operations. A real deployment would put TLS in front (a load balancer with a certificate) or use Session Manager port forwarding.
- Requests without `X-Agent-Key` keep working as before. Anyone inside the VPC (the bench host) still has the full API; the API itself has no authentication.
- The bench host's public IP changes at every lab session (stop/start), so the MCP client's `KV_MCP_URL` and possibly `AgentCidr` change with it.
- If SSM cannot be written, `deploy.sh` stores the key in `s3://<bucket>/secrets/agent-key.txt` and says so.

## Where it lives

- `capstone-m4/mcp/kvstore_mcp.py`, `mcp/selftest.py`, `mcp/claude_desktop_config.example.json`
- `capstone-m4/app/kvstore/agent.py` (`AgentPolicy.check`, a `Router.before` hook), `gateway.py`
- `capstone-m4/app/kvstore/coordinator.py`: create-only PUT for agents
- `capstone-m4/iac/app.yaml`: `AgentCidr`, `BenchFromAgents`
- `capstone-m4/scripts/deploy.sh`: `agent_config`
- `capstone-m4/deploy/install.sh`: copies `config/agent.json` to `/etc/kvstore/agent.json` (mode 0640, group kvstore)

## To verify

- `tests/test_m4.py`: `AgentAccess`, `AgentGateway`, `McpProtocol`, `McpAgainstGateway`
- `mcp/selftest.py` against the gateway (CI and the bench host): eleven checks, including create-only, a refused table and a wrong key
- Claude Desktop with the server configured: the four tools are listed; a request to update or list is refused or impossible; delete asks for approval (`docs/m4/aws_checks.md`, check 9)
