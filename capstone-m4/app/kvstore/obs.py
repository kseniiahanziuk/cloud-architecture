"""Observability on every node (M4; ADRs 0013, 0016, 0018).

Trace IDs: every request carries one in X-Trace-Id. The HTTP server takes it
from the request (or makes a new one), keeps it in a thread-local for the
handler, sends it back in the answer, and the node -> node client passes it
on. Quorum reads run in a thread pool, so the coordinator hands the ID to the
pool threads explicitly (with_trace).

Logs: one JSON object per line, with the node's role, shard and replica and
the current trace ID. Request lines (logger kvstore.access) and node -> node
calls (kvstore.calls) go to the log file; on the console (journald) only
when they are slow or failed, so journald is not flooded under load.

Metrics: counters per (operation, status) and a latency histogram per
operation, cumulative since the process started. GET /metrics returns a
snapshot; the monitor on the bench host takes the difference between two
snapshots a minute apart and turns it into per-minute counts and
percentiles (monitor.py).
"""
from __future__ import annotations

import bisect
import json
import logging
import logging.handlers
import os
import re
import sys
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

# ---------------------------------------------------------------- trace IDs
TRACE_HEADER = "X-Trace-Id"
_TRACE_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_local = threading.local()


def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def valid_trace_id(value: Optional[str]) -> bool:
    return bool(value) and bool(_TRACE_RE.match(value))  # type: ignore[arg-type]


def current_trace() -> Optional[str]:
    return getattr(_local, "trace", None)


def set_trace(trace_id: Optional[str]) -> None:
    _local.trace = trace_id


def with_trace(fn: Callable[..., Any], trace_id: Optional[str]) -> Callable[..., Any]:
    """Wrap fn so that it runs with trace_id set (for thread pools)."""
    def run(*args: Any, **kwargs: Any) -> Any:
        before = current_trace()
        set_trace(trace_id)
        try:
            return fn(*args, **kwargs)
        finally:
            set_trace(before)
    return run


# ---------------------------------------------------------------- logging
NODE: Dict[str, Any] = {}          # role, node, shard, replica: added to every line
SLOW_MS = 300.0                    # request lines at or above this go to the console too
_RESERVED = set(vars(logging.LogRecord("x", 0, "x", 0, "x", None, None))) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        line: Dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + ".%03dZ" % record.msecs,
            "level": record.levelname,
            "logger": record.name,
        }
        line.update(NODE)
        trace = getattr(record, "trace_id", None) or current_trace()
        if trace:
            line["trace_id"] = trace
        line["msg"] = record.getMessage()
        for k, v in record.__dict__.items():
            if k not in _RESERVED and k not in line and not k.startswith("_"):
                line[k] = v
        if record.exc_info:
            line["exc"] = self.formatException(record.exc_info)
        return json.dumps(line, separators=(",", ":"), default=str, ensure_ascii=False)


class ConsoleFilter(logging.Filter):
    """With a log file, request and call lines reach the console only when
    they are slow or failed; everything else always does."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name not in ("kvstore.access", "kvstore.calls"):
            return True
        return record.levelno >= logging.WARNING


def setup_logging(level: str = "INFO", node: Optional[Dict[str, Any]] = None, log_file: Optional[str] = None,
                  json_console: bool = True, access_to_console: bool = False) -> None:
    NODE.clear()
    NODE.update({k: v for k, v in (node or {}).items() if v})
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
    root.setLevel(level.upper())
    fmt: logging.Formatter = JsonFormatter() if json_console else logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s")
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(fmt)
    if log_file or not access_to_console:
        console.addFilter(ConsoleFilter())
    root.addHandler(console)
    if log_file:
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
        fh = logging.handlers.RotatingFileHandler(log_file, maxBytes=20 * 1024 * 1024, backupCount=3,
                                                  encoding="utf-8")
        fh.setFormatter(JsonFormatter())
        root.addHandler(fh)


# ---------------------------------------------------------------- metrics
# Upper bounds of the latency buckets, in milliseconds; the last bucket is open.
BUCKETS_MS: Tuple[float, ...] = (1, 2, 3, 5, 7, 10, 15, 20, 30, 50, 75, 100, 150, 200, 300, 500, 750,
                                 1000, 1500, 2000, 3000, 5000)


class Histogram:
    __slots__ = ("counts", "sum_ms", "count", "max_ms")

    def __init__(self) -> None:
        self.counts = [0] * (len(BUCKETS_MS) + 1)
        self.sum_ms = 0.0
        self.count = 0
        self.max_ms = 0.0

    def observe(self, ms: float) -> None:
        self.counts[bisect.bisect_left(BUCKETS_MS, ms)] += 1
        self.sum_ms += ms
        self.count += 1
        if ms > self.max_ms:
            self.max_ms = ms

    def to_dict(self) -> Dict[str, Any]:
        return {"counts": list(self.counts), "sum_ms": round(self.sum_ms, 3), "count": self.count,
                "max_ms": round(self.max_ms, 3)}


class Metrics:
    """Counters and histograms, cumulative since start; thread-safe."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self.started = clock()
        self.instance = uuid.uuid4().hex[:8]        # tells the monitor that the process restarted
        self.requests: Dict[Tuple[str, int], int] = {}
        self.latency: Dict[str, Histogram] = {}
        self.counters: Dict[str, int] = {}

    def observe(self, op: str, status: int, seconds: float) -> None:
        ms = seconds * 1000.0
        with self._lock:
            key = (op, status)
            self.requests[key] = self.requests.get(key, 0) + 1
            h = self.latency.get(op)
            if h is None:
                h = self.latency[op] = Histogram()
            h.observe(ms)

    def incr(self, name: str, by: int = 1) -> None:
        with self._lock:
            self.counters[name] = self.counters.get(name, 0) + by

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "instance": self.instance,
                "started": self.started,
                "taken": self._clock(),
                "buckets_ms": list(BUCKETS_MS),
                "requests": [{"op": op, "status": st, "count": n} for (op, st), n in sorted(self.requests.items())],
                "latency": {op: h.to_dict() for op, h in sorted(self.latency.items())},
                "counters": dict(self.counters),
            }


# ---------------------------------------------------------------- snapshot arithmetic (monitor)
def delta(prev: Optional[Dict[str, Any]], cur: Dict[str, Any]) -> Dict[str, Any]:
    """What happened between two snapshots of one process. If there is no
    previous snapshot or the process restarted (other instance id), the whole
    current snapshot counts as the interval: an overestimate for one minute,
    never a negative count."""
    if not prev or prev.get("instance") != cur.get("instance"):
        prev = {"requests": [], "latency": {}, "counters": {}}
    before = {(r["op"], r["status"]): r["count"] for r in prev.get("requests", [])}
    requests = []
    for r in cur.get("requests", []):
        n = r["count"] - before.get((r["op"], r["status"]), 0)
        if n > 0:
            requests.append({"op": r["op"], "status": r["status"], "count": n})
    latency = {}
    for op, h in cur.get("latency", {}).items():
        p = prev.get("latency", {}).get(op)
        counts = [c - (p["counts"][i] if p else 0) for i, c in enumerate(h["counts"])]
        n = h["count"] - (p["count"] if p else 0)
        if n > 0:
            latency[op] = {"counts": counts, "count": n, "sum_ms": h["sum_ms"] - (p["sum_ms"] if p else 0.0)}
    counters = {k: v - prev.get("counters", {}).get(k, 0) for k, v in cur.get("counters", {}).items()}
    return {"requests": requests, "latency": latency, "counters": counters,
            "seconds": max(0.0, cur.get("taken", 0) - (prev.get("taken") or cur.get("started", 0)))}


def merge_counts(hists: List[Dict[str, Any]]) -> List[int]:
    out = [0] * (len(BUCKETS_MS) + 1)
    for h in hists:
        for i, c in enumerate(h["counts"]):
            out[i] += c
    return out


def percentile(counts: List[int], q: float) -> Optional[float]:
    """q-th percentile (0 < q <= 1) from bucket counts, interpolated linearly
    inside the bucket. The open last bucket reports its lower bound (the
    real value is at least that). None without observations."""
    total = sum(counts)
    if total <= 0:
        return None
    rank = q * total
    seen = 0
    for i, c in enumerate(counts):
        if c and seen + c >= rank:
            lo = BUCKETS_MS[i - 1] if i > 0 else 0.0
            if i >= len(BUCKETS_MS):
                return float(lo)
            hi = BUCKETS_MS[i]
            return round(lo + (hi - lo) * (rank - seen) / c, 3)
        seen += c
    return float(BUCKETS_MS[-1])
