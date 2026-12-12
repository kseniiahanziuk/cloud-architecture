"""HTTP layer: error types and a minimal JSON-over-HTTP server (ADR 0004, 0007).

M4: every request gets a trace ID (X-Trace-Id, taken from the request or new),
is timed and counted per operation in the node's Metrics, and is written as
one JSON line to the kvstore.access log (obs.py, ADRs 0013 and 0018).

Errors: every error body is {"error": {"code": ..., "message": ...}}; a KvError
subclass carries its HTTP status, and from_response() turns a shard's error
response back into the same exception on the coordinator.

Server, on top of http.server:
- routing table with path templates such as "/tables/{table}/items/{pk}";
- the raw path is split on "/" before percent-decoding, so a key may contain
  "%2F" and still be one segment;
- HTTP/1.1 with keep-alive: every response carries Content-Length, and the
  request body is always read fully, so the connection can be reused;
- KvError subclasses become their status code and error body; any other
  exception becomes 500 and is logged with its traceback.
"""
from __future__ import annotations

import json
import logging
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from urllib.parse import parse_qs, unquote, urlsplit

from . import obs


class KvError(Exception):
    status = 500
    code = "INTERNAL"

    def __init__(self, message: str, code: Optional[str] = None, **extra: Any) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.extra = extra

    def to_body(self) -> Dict[str, Any]:
        err: Dict[str, Any] = {"code": self.code, "message": self.message}
        err.update(self.extra)
        return {"error": err}


class ValidationError(KvError):
    status = 400
    code = "VALIDATION_ERROR"


class NotFound(KvError):
    status = 404
    code = "NOT_FOUND"


class Conflict(KvError):
    status = 409
    code = "CONFLICT"


class MethodNotAllowed(KvError):
    status = 405
    code = "METHOD_NOT_ALLOWED"


class Unavailable(KvError):
    status = 503
    code = "SHARD_UNAVAILABLE"


class Unauthorized(KvError):
    """M4: an agent request without a valid X-Agent-Key (ADR 0015)."""
    status = 401
    code = "AGENT_KEY_INVALID"


class Forbidden(KvError):
    """M4: an agent request outside what agents may do (ADR 0015)."""
    status = 403
    code = "AGENT_FORBIDDEN"


class NotLeader(KvError):
    """A write sent to a follower (M3): only the shard's leader takes writes."""
    status = 421
    code = "NOT_LEADER"


# status code -> class, used by the shard client to turn a shard's error
# response back into the same exception on the coordinator.
BY_STATUS = {400: ValidationError, 401: Unauthorized, 403: Forbidden, 404: NotFound, 405: MethodNotAllowed,
             409: Conflict, 421: NotLeader, 503: Unavailable}


def from_response(status: int, body: Dict[str, Any]) -> KvError:
    err = body.get("error", {}) if isinstance(body, dict) else {}
    cls = BY_STATUS.get(status, KvError)
    extra = {k: v for k, v in err.items() if k not in ("code", "message")}
    return cls(err.get("message", "error from shard (HTTP %d)" % status), err.get("code"), **extra)


log = logging.getLogger("kvstore.http")
access = logging.getLogger("kvstore.access")

MAX_BODY = 4 * 1024 * 1024  # 4 MiB per request is plenty for items and replication batches


class Request:
    def __init__(self, method: str, segments: List[str], query: Dict[str, List[str]],
                 headers: Mapping[str, str], body: bytes) -> None:
        self.method = method
        self.segments = segments
        self.query = query
        self.headers = headers
        self.body = body
        self.params: Dict[str, str] = {}
        self.op = "unmatched"                 # operation name of the matched route, for metrics
        self.log_fields: Dict[str, Any] = {}  # extra fields a handler adds to the access line

    def arg(self, name: str) -> Optional[str]:
        values = self.query.get(name)
        return values[0] if values else None

    def json(self) -> Any:
        if not self.body:
            raise ValidationError("request body is required")
        try:
            return json.loads(self.body)
        except (ValueError, UnicodeDecodeError) as e:
            raise ValidationError(f"request body is not valid JSON: {e}") from None


class Response:
    def __init__(self, status: int, body: Any = None, headers: Optional[Dict[str, str]] = None) -> None:
        self.status = status
        self.body = body
        self.headers = headers or {}


Handler = Callable[[Request], Response]


class Router:
    def __init__(self) -> None:
        self._routes: List[Tuple[str, List[str], Handler, str]] = []
        self.before: Optional[Callable[[Request], None]] = None   # runs after matching, before the handler

    def add(self, method: str, template: str, handler: Handler, op: str = "other") -> None:
        """op names the operation in metrics and logs (for example "get", "put")."""
        parts = template.strip("/").split("/") if template.strip("/") else []
        self._routes.append((method, parts, handler, op))

    def routes(self) -> List[Tuple[str, str]]:
        return [(m, "/" + "/".join(p)) for m, p, _, _ in self._routes]

    @staticmethod
    def _match(parts: List[str], segments: List[str]) -> Optional[Dict[str, str]]:
        if len(parts) != len(segments):
            return None
        params: Dict[str, str] = {}
        for p, s in zip(parts, segments):
            if p.startswith("{") and p.endswith("}"):
                params[p[1:-1]] = s
            elif p != s:
                return None
        return params

    def dispatch(self, req: Request) -> Response:
        path_matched = False
        for method, parts, handler, op in self._routes:
            params = self._match(parts, req.segments)
            if params is None:
                continue
            path_matched = True
            if method == req.method:
                req.params = params
                req.op = op
                if self.before is not None:
                    self.before(req)
                return handler(req)
        if path_matched:
            raise MethodNotAllowed(f"{req.method} is not allowed on this path")
        raise NotFound("no such endpoint", "NOT_FOUND")


class KvHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, address: Tuple[str, int], router: Router, access_log: bool = False,
                 metrics: Optional[obs.Metrics] = None) -> None:
        self.router = router
        self.access_log = access_log
        self.metrics = metrics
        self._open: set = set()
        self._open_lock = threading.Lock()
        super().__init__(address, KvRequestHandler)

    # Open connections are tracked so that stopping the server also ends
    # keep-alive connections; otherwise their threads would go on serving.
    def process_request(self, request, client_address):  # type: ignore[override]
        with self._open_lock:
            self._open.add(request)
        super().process_request(request, client_address)

    def shutdown_request(self, request):  # type: ignore[override]
        with self._open_lock:
            self._open.discard(request)
        super().shutdown_request(request)

    def close_connections(self) -> None:
        with self._open_lock:
            conns = list(self._open)
        for sock in conns:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def stop(self) -> None:
        """Stop accepting, end open connections, release the port."""
        self.shutdown()
        self.close_connections()
        self.server_close()


class KvRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "kvstore"
    sys_version = ""
    timeout = 120  # idle keep-alive connections are closed after this many seconds
    server: KvHTTPServer

    def setup(self) -> None:
        super().setup()
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def do_GET(self) -> None: self._handle()
    def do_HEAD(self) -> None: self._handle()
    def do_POST(self) -> None: self._handle()
    def do_PUT(self) -> None: self._handle()
    def do_PATCH(self) -> None: self._handle()
    def do_DELETE(self) -> None: self._handle()

    def _read_body(self) -> bytes:
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            self.close_connection = True
            raise ValidationError("chunked request bodies are not supported; send Content-Length")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.close_connection = True
            raise ValidationError("invalid Content-Length") from None
        if length > MAX_BODY:
            self.close_connection = True
            raise ValidationError(f"request body larger than {MAX_BODY} bytes")
        return self.rfile.read(length) if length > 0 else b""

    def _handle(self) -> None:
        t0 = time.perf_counter()
        started_us = int(time.time() * 1_000_000)
        incoming = self.headers.get(obs.TRACE_HEADER)
        trace = incoming if obs.valid_trace_id(incoming) else obs.new_trace_id()
        obs.set_trace(trace)
        req: Optional[Request] = None
        try:
            body = self._read_body()
            url = urlsplit(self.path)
            segments = [unquote(s) for s in url.path.split("/")[1:]]
            if segments and segments[-1] == "":
                segments.pop()  # tolerate a trailing slash
            req = Request(self.command, segments, parse_qs(url.query, keep_blank_values=True), self.headers, body)
            resp = self.server.router.dispatch(req)
        except KvError as e:
            resp = Response(e.status, e.to_body())
        except Exception:  # noqa: BLE001 - last line of defence, logged with traceback
            log.exception("unhandled error on %s %s", self.command, self.path)
            resp = Response(500, {"error": {"code": "INTERNAL", "message": "internal error, see node log"}})
        resp.headers.setdefault(obs.TRACE_HEADER, trace)
        self._send(resp)
        seconds = time.perf_counter() - t0
        op = req.op if req is not None else "unmatched"
        if self.server.metrics is not None and op not in ("metrics",):
            self.server.metrics.observe(op, resp.status, seconds)
        self._access(req, op, resp, seconds, started_us)
        obs.set_trace(None)

    def _access(self, req: Optional[Request], op: str, resp: Response, seconds: float, started_us: int) -> None:
        if op in ("metrics", "health", "replication_log", "heartbeat"):
            return                                  # polled every few seconds; would drown the rest
        ms = round(seconds * 1000.0, 2)
        level = logging.WARNING if resp.status >= 500 or ms >= obs.SLOW_MS else logging.INFO
        if not access.isEnabledFor(level):
            return
        fields: Dict[str, Any] = {"kind": "request", "method": self.command, "path": urlsplit(self.path).path,
                                  "op": op, "status": resp.status, "ms": ms, "start_us": started_us,
                                  "client": self.client_address[0]}
        if req is not None:
            fields.update(req.log_fields)
        if isinstance(resp.body, dict) and isinstance(resp.body.get("error"), dict):
            fields["error"] = resp.body["error"].get("code")
        access.log(level, "%s %s %d %.1f ms", self.command, fields["path"], resp.status, ms, extra=fields)

    def _send(self, resp: Response) -> None:
        payload = b"" if resp.body is None else json.dumps(resp.body, separators=(",", ":")).encode("utf-8")
        try:
            self.send_response(resp.status)
            if resp.body is not None:
                self.send_header("Content-Type", "application/json")
            for k, v in resp.headers.items():
                self.send_header(k, v)
            # HEAD gets the headers only; Content-Length 0 keeps keep-alive simple.
            self.send_header("Content-Length", "0" if self.command == "HEAD" else str(len(payload)))
            if self.close_connection:
                self.send_header("Connection", "close")
            # Headers and body leave in one write. Two small writes on a
            # keep-alive connection meet Nagle's algorithm and delayed ACKs,
            # which adds about 40 ms per request.
            if self.command != "HEAD" and payload:
                self._headers_buffer.append(b"\r\n" + payload)
                self.flush_headers()
            else:
                self.end_headers()
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True

    def log_message(self, fmt: str, *args: Any) -> None:  # called by send_response for every request
        pass  # M4: replaced by the JSON line in _access()

    def log_error(self, fmt: str, *args: Any) -> None:
        msg = fmt % args
        # An idle keep-alive connection reaching `timeout` is normal, not a warning.
        level = logging.DEBUG if msg.startswith("Request timed out") else logging.WARNING
        log.log(level, "%s %s", self.address_string(), msg)


def serve(host: str, port: int, router: Router, access_log: bool = False,
          metrics: Optional[obs.Metrics] = None) -> KvHTTPServer:
    """Create the server (bound and listening). The caller runs serve_forever()."""
    return KvHTTPServer((host, port), router, access_log, metrics)
