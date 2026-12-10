"""Coordinator -> shard client (ADR 0004, design.md "Failure behaviour").

Each coordinator thread keeps one persistent HTTP/1.1 connection per shard
(thread-local, so no locking and no connection is shared between requests in
flight). ThreadingHTTPServer gives every client connection its own thread, so
a YCSB client with 8 connections ends up using 8 connections per shard.

Retry rule: if a connection that has already carried a request fails before
an answer arrives, it was most likely closed by the shard while idle, so the
request is sent once more on a new connection. A failure on a fresh
connection, or a timeout, is not retried: the shard is reported unavailable.
"""
from __future__ import annotations

import http.client
import json
import socket
import threading
import urllib.error
import urllib.request
from typing import Any, Dict, Tuple
from urllib.parse import urlsplit

from .httpserver import Unavailable, from_response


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

    def call(self, shard_id: str, url: str, op: str, args: Dict[str, Any]) -> Dict[str, Any]:
        body = json.dumps(args, separators=(",", ":")).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        conns = self._conns()
        for attempt in (1, 2):
            conn = conns.get(url)
            reused = conn is not None
            try:
                if conn is None:
                    host, port = parse_base_url(url)
                    conn = http.client.HTTPConnection(host, port, timeout=self.connect_timeout)
                    conn.connect()
                    conn.sock.settimeout(self.timeout)
                    conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    conns[url] = conn
                conn.request("POST", "/internal/" + op, body, headers)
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
                raise Unavailable(f"shard {shard_id} at {url} is unavailable: {e.__class__.__name__}: {e}",
                                  "SHARD_UNAVAILABLE", shard_id=shard_id) from None
        try:
            parsed = json.loads(data) if data else {}
        except ValueError:
            raise Unavailable(f"shard {shard_id} sent a non-JSON answer", "SHARD_UNAVAILABLE", shard_id=shard_id) from None
        if resp.status == 200:
            return parsed
        raise from_response(resp.status, parsed)

    def close(self) -> None:
        for url in list(self._conns()):
            self._drop(url)


def post_json(url: str, payload: Dict[str, Any], timeout: float = 3.0) -> Tuple[int, Dict[str, Any]]:
    """One-off JSON POST on a new connection (shard heartbeats, every few seconds).
    Returns (status, body); raises OSError if the server cannot be reached."""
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
