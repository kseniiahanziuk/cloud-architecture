"""Node -> node HTTP client (ADR 0004; M3: coordinator -> replicas, follower -> leader).

Each calling thread keeps one persistent HTTP/1.1 connection per target URL
(thread-local, so no locking and no connection is shared between requests in
flight). The coordinator's request threads and its quorum-read pool threads
(quorum.py) each have their own; a follower's replication thread has one to
its leader.

Retry rule: if a connection that has already carried a request fails before
an answer arrives, it was most likely closed by the other side while idle, so
the request is sent once more on a new connection. A failure on a fresh
connection, or a timeout, is not retried: the node is reported unavailable.

M4: every request carries the caller's trace ID (X-Trace-Id) and is written as
one JSON line to the kvstore.calls log with target, status and duration, so a
request can be followed from the coordinator to the replicas (ADR 0018).
"""
from __future__ import annotations

import http.client
import json
import logging
import socket
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode, urlsplit

from . import obs
from .httpserver import KvError, Unavailable, from_response

calls = logging.getLogger("kvstore.calls")


def parse_base_url(url: str) -> Tuple[str, int]:
    u = urlsplit(url)
    if u.scheme != "http" or not u.hostname:
        raise ValueError(f"expected http://host:port, got {url!r}")
    return u.hostname, u.port or 80


class ShardClient:
    def __init__(self, connect_timeout: float = 1.0, timeout: float = 3.0) -> None:
        self.connect_timeout = connect_timeout
        self.timeout = timeout
        self._local = threading.local()

    def _conns(self) -> Dict[str, http.client.HTTPConnection]:
        conns = getattr(self._local, "conns", None)
        if conns is None:
            conns = self._local.conns = {}
        return conns

    def _drop(self, url: str) -> None:
        conn = self._conns().pop(url, None)
        if conn is not None:
            conn.close()

    def request(self, name: str, url: str, method: str, path: str, args: Optional[Dict[str, Any]] = None,
                timeout: Optional[float] = None, log_call: bool = True) -> Dict[str, Any]:
        """JSON request to a node. Returns the parsed body of a 200 answer;
        other answers become the matching KvError; no answer is Unavailable."""
        t0 = time.perf_counter()
        started_us = int(time.time() * 1_000_000)
        status = 0
        try:
            result, status = self._request(name, url, method, path, args, timeout)
            return result
        except KvError as e:   # no answer (REPLICA_UNAVAILABLE) is logged as status 0
            status = 0 if e.code == "REPLICA_UNAVAILABLE" else e.status
            raise
        finally:
            if log_call:
                ms = round((time.perf_counter() - t0) * 1000.0, 2)
                level = logging.WARNING if status == 0 or status >= 500 or ms >= obs.SLOW_MS else logging.INFO
                if calls.isEnabledFor(level):
                    calls.log(level, "-> %s %s %s %d %.1f ms", name, method, path.split("?")[0], status, ms,
                              extra={"kind": "call", "target": name, "method": method, "path": path.split("?")[0],
                                     "status": status, "ms": ms, "start_us": started_us})

    def _request(self, name: str, url: str, method: str, path: str, args: Optional[Dict[str, Any]],
                 timeout: Optional[float]) -> Tuple[Dict[str, Any], int]:
        body = None if args is None else json.dumps(args, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json"} if body is not None else {}
        trace = obs.current_trace()
        if trace:
            headers[obs.TRACE_HEADER] = trace
        conns = self._conns()
        read_timeout = timeout or self.timeout
        for attempt in (1, 2):
            conn = conns.get(url)
            reused = conn is not None
            try:
                if conn is None:
                    host, port = parse_base_url(url)
                    conn = http.client.HTTPConnection(host, port, timeout=self.connect_timeout)
                    conn.connect()
                    conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conns[url] = conn
                conn.sock.settimeout(read_timeout)
                conn.request(method, path, body, headers)
                resp = conn.getresponse()
                data = resp.read()
                if resp.will_close:
                    self._drop(url)
                break
            except (OSError, http.client.HTTPException) as e:
                self._drop(url)
                stale = reused and not isinstance(e, socket.timeout)
                if attempt == 1 and stale:
                    continue
                raise Unavailable(f"{name} at {url} did not answer: {e.__class__.__name__}: {e}",
                                  "REPLICA_UNAVAILABLE", replica=name) from None
        try:
            parsed = json.loads(data) if data else {}
        except ValueError:
            raise Unavailable(f"{name} sent a non-JSON answer", "REPLICA_UNAVAILABLE", replica=name) from None
        if resp.status == 200:
            return parsed, 200
        raise from_response(resp.status, parsed)

    def call(self, name: str, url: str, op: str, args: Dict[str, Any],
             timeout: Optional[float] = None) -> Dict[str, Any]:
        """Record operation on a replica: POST /internal/<op>."""
        return self.request(name, url, "POST", "/internal/" + op, args, timeout)

    def get(self, name: str, url: str, path: str, query: Optional[Dict[str, Any]] = None,
            timeout: Optional[float] = None, log_call: bool = True) -> Dict[str, Any]:
        q = {k: v for k, v in (query or {}).items() if v is not None}
        return self.request(name, url, "GET", path + ("?" + urlencode(q) if q else ""), None, timeout, log_call)

    def close(self) -> None:
        for url in list(self._conns()):
            self._drop(url)


def post_json(url: str, payload: Dict[str, Any], timeout: float = 3.0) -> Tuple[int, Dict[str, Any]]:
    """One-off JSON POST on a new connection (replica heartbeats, every few
    seconds). Returns (status, body); raises OSError if the server cannot be reached."""
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:  # 4xx/5xx still carry a JSON body
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
