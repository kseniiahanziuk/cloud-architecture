"""What an AI agent may do through the coordinator (M4, ADR 0015).

A request is an agent request when it carries an X-Agent-Key header. The MCP
server (mcp/kvstore_mcp.py) always sends it; the agent gateway on the bench
host refuses to forward anything without it. The coordinator then checks:

1. the key: its SHA-256 must equal the configured one (compared in constant
   time). The coordinator never sees the key in its configuration, only the
   hash, read at start from /etc/kvstore/agent.json (written from S3 by
   install.sh) or given with --agent-key for local runs. No configuration:
   every agent request gets 401 AGENT_ACCESS_DISABLED.
2. the operation: only EXISTS (HEAD item), READ (GET item), CREATE (PUT item,
   always as create-only, as if If-None-Match: * were sent), DELETE (DELETE
   item) and DESCRIBE (GET /tables/{table}, so the agent can learn the key
   schema). Anything else is 403 AGENT_FORBIDDEN: updates, partition queries
   (no listing or scanning), table and cluster endpoints, X-Kv-Timestamp.
3. the table: only the allowed tables (default agent_notes): 403
   TABLE_NOT_ALLOWED otherwise.
4. the size: a CREATE body of at most MAX_AGENT_BODY bytes.

Agent requests are marked in the access log (agent=true, table); the key and
the record values are never logged.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from typing import Any, Dict, Iterable, Optional

from .httpserver import Forbidden, Request, Unauthorized

log = logging.getLogger("kvstore.agent")

AGENT_HEADER = "X-Agent-Key"
AGENT_OPS = {"get": "READ", "exists": "EXISTS", "put": "CREATE", "delete": "DELETE", "describe_table": "DESCRIBE"}
MAX_AGENT_BODY = 16 * 1024
DEFAULT_TABLES = ("agent_notes",)


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


class AgentPolicy:
    def __init__(self, key_sha256: Optional[str], tables: Iterable[str] = DEFAULT_TABLES) -> None:
        self.key_sha256 = (key_sha256 or "").strip().lower() or None
        self.tables = sorted({t for t in tables if t})

    @property
    def enabled(self) -> bool:
        return self.key_sha256 is not None

    @classmethod
    def load(cls, path: Optional[str] = None, raw_key: Optional[str] = None,
             tables: Optional[str] = None) -> "AgentPolicy":
        """--agent-key (raw, local runs) wins over the file; --agent-tables
        (comma-separated) wins over the file's list."""
        digest: Optional[str] = key_hash(raw_key) if raw_key else None
        names: Iterable[str] = DEFAULT_TABLES
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    cfg = json.load(f)
                digest = digest or cfg.get("key_sha256")
                names = cfg.get("tables") or names
            except (OSError, ValueError) as e:
                log.error("cannot read agent configuration %s: %s; agent access disabled", path, e)
        if tables:
            names = [t.strip() for t in tables.split(",")]
        return cls(digest, names)

    def describe(self) -> Dict[str, Any]:
        return {"enabled": self.enabled, "tables": self.tables, "operations": sorted(AGENT_OPS.values())}

    def check(self, req: Request) -> None:
        """Router.before hook: returns for ordinary requests and allowed agent
        requests, raises 401/403 otherwise."""
        key = req.headers.get(AGENT_HEADER)
        if key is None:
            return
        req.log_fields["agent"] = True
        if not self.enabled:
            raise Unauthorized("agent access is not configured on this coordinator", "AGENT_ACCESS_DISABLED")
        if not hmac.compare_digest(key_hash(key), self.key_sha256 or ""):
            raise Unauthorized("invalid agent key", "AGENT_KEY_INVALID")
        if req.op not in AGENT_OPS:
            raise Forbidden(f"agents may only use {', '.join(sorted(set(AGENT_OPS.values())))}; "
                            f"{req.method} {'/'.join(req.segments)} is not one of them", "AGENT_FORBIDDEN")
        table = req.params.get("table", "")
        req.log_fields["table"] = table
        if table not in self.tables:
            raise Forbidden(f"table {table!r} is not open to agents (allowed: {', '.join(self.tables) or 'none'})",
                            "TABLE_NOT_ALLOWED")
        if req.headers.get("X-Kv-Timestamp") is not None:
            raise Forbidden("agents may not set X-Kv-Timestamp", "AGENT_FORBIDDEN")
        if req.op == "put" and len(req.body) > MAX_AGENT_BODY:
            raise Forbidden(f"an agent may write at most {MAX_AGENT_BODY} bytes per record", "AGENT_FORBIDDEN")
