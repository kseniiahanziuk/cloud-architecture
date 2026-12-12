"""Agent gateway on the bench host (M4, ADR 0015).

The coordinator has no public address. An MCP server on the operator's
laptop reaches the store through this small forwarder, which listens on the
bench host's public address (port 8090, open only to the CIDR given in the
stack parameter AgentCidr) and forwards a narrow set of requests to the
coordinator:

  GET    /tables/{table}                     DESCRIBE (key schema)
  HEAD   /tables/{table}/items/{pk}[/{sk}]   EXISTS
  GET    /tables/{table}/items/{pk}[/{sk}]   READ
  PUT    /tables/{table}/items/{pk}[/{sk}]   CREATE
  DELETE /tables/{table}/items/{pk}[/{sk}]   DELETE
  GET    /gateway/health                     answered here

Everything else is 404 here and never reaches the coordinator. A request
without X-Agent-Key is refused (401) before forwarding; the coordinator checks
the key itself and decides what the agent may do (agent.py), so the gateway
is a second fence, not the only one. A token bucket limits the request rate.
Keys and record values are never logged.
"""
from __future__ import annotations

import http.client
import json
import logging
import threading
import time
from typing import Any, Dict
from urllib.parse import quote

from . import obs
from .agent import AGENT_HEADER, MAX_AGENT_BODY
from .client import parse_base_url
from .httpserver import KvError, Request, Response, Router, Unauthorized, serve

log = logging.getLogger("kvstore.gateway")

FORWARD_HEADERS = ("Content-Type", "If-None-Match", AGENT_HEADER, obs.TRACE_HEADER)
RETURN_HEADERS = ("X-Kv-Version", "X-Kv-Timestamp", "X-Kv-Conflict")


class TooMany(KvError):
    status = 429
    code = "RATE_LIMITED"


class BodyTooLarge(KvError):
    status = 413
    code = "BODY_TOO_LARGE"


class TokenBucket:
    def __init__(self, rate: float, burst: float, clock=time.monotonic) -> None:
        self.rate, self.burst, self.clock = rate, burst, clock
        self.tokens, self.t = burst, clock()
        self._lock = threading.Lock()

    def take(self) -> bool:
        with self._lock:
            now = self.clock()
            self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
            self.t = now
            if self.tokens >= 1:
                self.tokens -= 1
                return True
            return False


class Gateway:
    def __init__(self, coordinator_url: str, rate: float = 20.0, timeout: float = 10.0) -> None:
        self.host, self.port = parse_base_url(coordinator_url)
        self.timeout = timeout
        self.bucket = TokenBucket(rate, 2 * rate)
        self.metrics = obs.Metrics()
        r = Router()
        r.add("GET", "/gateway/health", self.health, "health")
        r.add("GET", "/tables/{table}", self.forward, "describe_table")
        for t in ("/tables/{table}/items/{pk}", "/tables/{table}/items/{pk}/{sk}"):
            r.add("GET", t, self.forward, "get")
            r.add("HEAD", t, self.forward, "exists")
            r.add("PUT", t, self.forward, "put")
            r.add("DELETE", t, self.forward, "delete")
        r.before = self.admit
        self.router = r

    def health(self, req: Request) -> Response:
        return Response(200, {"status": "ok", "role": "gateway", "coordinator": f"{self.host}:{self.port}"})

    def admit(self, req: Request) -> None:
        if req.op == "health":
            return
        if not req.headers.get(AGENT_HEADER):
            raise Unauthorized(f"the gateway forwards agent requests only; send {AGENT_HEADER}", "AGENT_KEY_MISSING")
        if len(req.body) > MAX_AGENT_BODY:
            raise BodyTooLarge(f"body larger than {MAX_AGENT_BODY} bytes")
        if not self.bucket.take():
            raise TooMany("too many requests; slow down")
        req.log_fields["agent"] = True
        req.log_fields["table"] = req.params.get("table")

    def forward(self, req: Request) -> Response:
        path = "/" + "/".join(quote(s, safe="") for s in req.segments)
        headers: Dict[str, Any] = {h: req.headers[h] for h in FORWARD_HEADERS if req.headers.get(h) is not None}
        headers[obs.TRACE_HEADER] = obs.current_trace() or obs.new_trace_id()
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            conn.request(req.method, path, req.body or None, headers)
            resp = conn.getresponse()
            raw = resp.read()
            out = {h: resp.getheader(h) for h in RETURN_HEADERS if resp.getheader(h) is not None}
        except OSError as e:
            log.warning("coordinator did not answer: %s", e)
            return Response(502, {"error": {"code": "COORDINATOR_UNREACHABLE", "message": "the coordinator did "
                                            "not answer the gateway"}})
        finally:
            conn.close()
        body: Any = None
        if raw:
            try:
                body = json.loads(raw)
            except ValueError:
                body = {"error": {"code": "BAD_UPSTREAM", "message": "non-JSON answer from the coordinator"}}
        return Response(resp.status, body, out)


def run_gateway(args: Any) -> int:
    gw = Gateway(args.coordinator_url, args.rate)
    server = serve(args.host, args.port, gw.router, False, gw.metrics)
    log.info("agent gateway on %s:%d -> %s:%d, %.0f req/s", args.host, args.port, gw.host, gw.port, args.rate)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
    return 0
