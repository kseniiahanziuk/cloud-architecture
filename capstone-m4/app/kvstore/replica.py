"""Replica node: one member of a shard's replica set (M3; ADRs 0009 to 0012).

Every replica has the shard's records in memory and the shard's replication
log on its own disk (replog.py); at start it rebuilds its records from the log.
Roles are fixed by configuration (no failover in M3):

leader    takes every write of its shard. Under its write lock it checks the
          write against the current state, appends the result to its log with
          the next version (fsync) and applies it; then, outside the lock, it
          waits until W - 1 followers have stored the entry and answers. If
          they do not within ack_timeout, it answers 503 WRITE_NOT_CONFIRMED:
          the entry stays in its log, so the write's outcome is unknown.

follower  pulls the leader's log with long polling:
            GET <leader>/internal/replication/log?after=<my last version>&...
          The leader holds the request until there is something after that
          position (or `wait` seconds pass). The follower appends what it gets
          to its own log (one fsync per batch), applies it, and asks again from
          its new position. That next request is its acknowledgement: asking
          for "after 57" means 57 is on its disk. After a restart the same
          request asks only for what it missed.

Both roles answer versioned reads (POST /internal/get|exists|query|stats) for
the coordinator's quorum reads, register with the coordinator and repeat the
registration as a heartbeat. A follower that starts with an empty log
registers only after it has caught up with the leader's last version at its
start, so it is never asked for reads while it lacks confirmed writes.

M4: the leader stamps every write with a Last-Write-Wins timestamp from its
hybrid logical clock (storage.HLC, ADR 0017), restored from the log at start
so it never goes back; a write whose client timestamp is older than the
stored copy's is answered as lost and not logged. The leader also reports how
many seconds each follower is behind (the age of the oldest entry it does not
have yet), and every replica serves GET /metrics (obs.py, ADR 0013).
"""
from __future__ import annotations

import collections
import logging
import platform
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

from . import merkle, obs
from .client import ShardClient, post_json
from .httpserver import Conflict, KvError, NotFound, NotLeader, Request, Response, Router, Unavailable, ValidationError
from .replog import ReplicationLog
from .ring import replica_index
from .storage import HLC, READ_OPS, WRITE_OPS, Storage, plan_write, read_op

log = logging.getLogger("kvstore.replica")

MAX_BATCH = 500        # entries per fetch
MAX_WAIT = 10.0        # longest a leader holds a fetch


class QuorumSettings:
    """N, W, R (ADR 0009). Every node checks them at start."""

    def __init__(self, n: int = 3, w: int = 2, r: int = 2, allow_weak: bool = False) -> None:
        self.n, self.w, self.r = n, w, r
        if n < 1 or not 1 <= w <= n or not 1 <= r <= n:
            raise ValueError(f"need 1 <= W <= N and 1 <= R <= N, got N={n} W={w} R={r}")
        if r + w <= n and not allow_weak:
            raise ValueError(f"R + W must be greater than N for reads to see the latest write "
                             f"(N={n} W={w} R={r}); --allow-weak-quorum overrides this for experiments")
        self.weak = r + w <= n

    def to_dict(self) -> Dict[str, Any]:
        return {"n": self.n, "w": self.w, "r": self.r, "r_plus_w_gt_n": self.r + self.w > self.n}


class ReplicaNode:
    def __init__(self, shard_id: str, replica_id: str, role: str, data_dir: str, advertise_url: str,
                 coordinator_url: Optional[str], leader_url: Optional[str] = None,
                 settings: Optional[QuorumSettings] = None, version: str = "dev",
                 heartbeat_seconds: float = 5.0, ack_timeout: float = 1.0, poll_wait: float = 5.0,
                 client: Optional[ShardClient] = None) -> None:
        if role not in ("leader", "follower"):
            raise ValueError("role must be leader or follower")
        self.settings = settings or QuorumSettings()
        if replica_index(shard_id, replica_id) is None:
            raise ValueError(f"replica id must be {shard_id}-<n>, got {replica_id}")
        if role == "follower" and not leader_url:
            raise ValueError("a follower needs --leader-url")
        self.shard_id = shard_id
        self.replica_id = replica_id
        self.role = role
        self.advertise_url = advertise_url
        self.coordinator_url = coordinator_url.rstrip("/") if coordinator_url else None
        self.leader_url = leader_url.rstrip("/") if leader_url else None
        self.version = version
        self.heartbeat_seconds = heartbeat_seconds
        self.ack_timeout = ack_timeout
        self.poll_wait = poll_wait
        self.client = client or ShardClient(timeout=max(3.0, poll_wait + 3.0))
        self.started = time.time()

        self.storage = Storage()
        self.log = ReplicationLog(data_dir)
        self.log.open(self.storage.apply)
        self.hlc = HLC()
        self.hlc.observe(self.storage.max_ts)    # never below a timestamp already in the log
        self.metrics = obs.Metrics()
        # leader: when each entry was appended here (version, wall time), for lag in seconds
        self._appended: Deque[Tuple[int, float]] = collections.deque(maxlen=200000)

        # leader state: confirmed position of each follower; one condition for
        # "a new entry exists" (wakes fetches) and "a follower confirmed" (wakes writers)
        self._write_lock = threading.Lock()
        self._cond = threading.Condition()
        self.follower_positions: Dict[str, int] = {}
        self.follower_seen: Dict[str, float] = {}
        # follower state
        self.ready = role == "leader" or self.log.last_version > 0
        self.catch_up_target: Optional[int] = None
        self.leader_last_version: Optional[int] = None
        self.leader_reachable = False
        self.last_fetch_error: Optional[str] = None
        # counters since start
        self.entries_received = 0
        self.reads_served = 0
        self.writes_confirmed = 0
        self.writes_unconfirmed = 0

        self.registered = False
        self.last_heartbeat: Optional[float] = None
        self._stop = threading.Event()
        self._threads: List[threading.Thread] = []

        r = Router()
        r.add("GET", "/health", self.health, "health")
        r.add("GET", "/metrics", self.metrics_handler, "metrics")
        r.add("POST", "/internal/{op}", self.internal, "internal")
        r.add("GET", "/internal/replication/log", self.fetch, "replication_log")
        r.add("GET", "/internal/replication/status", self.status_handler, "replication_status")
        r.add("GET", "/internal/replication/merkle", self.merkle_nodes, "merkle")
        r.add("GET", "/internal/replication/merkle/{bucket}", self.merkle_bucket, "merkle")
        self.router = r

    # ---------- status ----------
    def status(self) -> Dict[str, Any]:
        st: Dict[str, Any] = {
            "shard_id": self.shard_id, "replica_id": self.replica_id, "role": self.role,
            "last_version": self.log.last_version, "log_id": self.log.log_id, "log_bytes": self.log.size_bytes(),
            "ready": self.ready, "reads_served": self.reads_served, "entries_received": self.entries_received,
            "quorum": self.settings.to_dict(),
        }
        if self.role == "leader":
            now = time.time()
            with self._cond:
                st["follower_positions"] = dict(self.follower_positions)
                st["follower_lag"] = {f: self.log.last_version - p for f, p in self.follower_positions.items()}
                st["follower_lag_seconds"] = {f: self.lag_seconds(p, now) for f, p in self.follower_positions.items()}
                st["follower_seconds_since_fetch"] = {f: round(now - t, 1) for f, t in self.follower_seen.items()}
            st["hlc"] = list(self.hlc.value())
            st["writes_confirmed"] = self.writes_confirmed
            st["writes_unconfirmed"] = self.writes_unconfirmed
        else:
            st.update(leader_url=self.leader_url, leader_reachable=self.leader_reachable,
                      leader_last_version=self.leader_last_version, catch_up_target=self.catch_up_target,
                      last_fetch_error=self.last_fetch_error)
            if self.leader_last_version is not None:
                st["lag"] = max(0, self.leader_last_version - self.log.last_version)
        return st

    def health(self, req: Request) -> Response:
        stats = self.storage.stats()
        return Response(200, {
            "status": "ok", "role": "shard", "shard_id": self.shard_id, "replica_id": self.replica_id,
            "replica_role": self.role, "version": self.version, "python_version": platform.python_version(),
            "uptime_seconds": round(time.time() - self.started, 1),
            "registered": self.registered, "coordinator_url": self.coordinator_url,
            "advertise_url": self.advertise_url, "last_heartbeat": self.last_heartbeat,
            "tables": stats, "items": sum(stats.values()), "replication": self.status(),
        })

    def status_handler(self, req: Request) -> Response:
        return Response(200, self.status())

    def lag_seconds(self, position: int, now: Optional[float] = None) -> float:
        """Leader: how long ago the oldest entry after `position` was
        appended here; 0 if the follower has everything. An entry older than
        this process (or than the remembered window) counts from the start."""
        now = time.time() if now is None else now
        if position >= self.log.last_version:
            return 0.0
        wanted = position + 1
        appended = self._appended
        t = self.started
        if appended and wanted >= appended[0][0]:
            idx = wanted - appended[0][0]
            if idx < len(appended):
                t = appended[idx][1]
        return round(max(0.0, now - t), 3)

    def metrics_handler(self, req: Request) -> Response:
        snap = self.metrics.snapshot()
        snap.update(node=self.replica_id, role="replica", replica_role=self.role, shard_id=self.shard_id,
                    ready=self.ready, last_version=self.log.last_version, items=sum(self.storage.stats().values()))
        if self.role == "leader":
            now = time.time()
            with self._cond:
                snap["follower_lag"] = {f: self.log.last_version - p for f, p in self.follower_positions.items()}
                snap["follower_lag_seconds"] = {f: self.lag_seconds(p, now) for f, p in self.follower_positions.items()}
        elif self.leader_last_version is not None:
            snap["lag"] = max(0, self.leader_last_version - self.log.last_version)
        return Response(200, snap)

    # ---------- record operations ----------
    def internal(self, req: Request) -> Response:
        op = req.params["op"]
        req.op = "replica_" + op if op in WRITE_OPS or op in READ_OPS else "internal"
        if op in WRITE_OPS:
            return Response(200, self.write(op, req.json()))
        if op in READ_OPS:
            if not self.ready:
                raise Unavailable(f"replica {self.replica_id} is still catching up with its leader",
                                  "REPLICA_NOT_READY", replica=self.replica_id)
            answer = read_op(self.storage, op, req.json())
            if op != "stats":
                self.reads_served += 1
            answer["replica_id"] = self.replica_id
            return Response(200, answer)
        raise NotFound(f"unknown operation '{op}'", "NOT_FOUND")

    def write(self, op: str, args: Any) -> Dict[str, Any]:
        if self.role != "leader":
            raise NotLeader(f"replica {self.replica_id} is a follower; writes go to the leader of {self.shard_id}",
                            replica=self.replica_id)
        s = self.storage
        # One write at a time per shard (ADR 0011). A separate lock from the storage's own,
        # so reads are not held up while the entry is fsynced.
        with self._write_lock:
            entry, answer = plan_write(s, op, args, self.hlc)
            if entry is None:                 # lost under Last-Write-Wins (ADR 0017): nothing is logged
                return answer
            entry["v"] = self.log.last_version + 1
            self.log.ensure_id()
            self.log.append([entry])          # fsync: stored on the leader
            self._appended.append((entry["v"], time.time()))
            s.apply(entry)
        with self._cond:
            self._cond.notify_all()           # wake the followers' long polls
        version = entry["v"]
        if not self.wait_for_followers(version):
            self.writes_unconfirmed += 1
            raise Unavailable(
                f"write {version} is stored on leader {self.replica_id}, but the {self.settings.w - 1} follower "
                f"confirmation(s) it needs did not arrive within {self.ack_timeout} s; its outcome is unknown "
                f"and it may still appear", "WRITE_NOT_CONFIRMED", version=version, shard_id=self.shard_id)
        self.writes_confirmed += 1
        answer["version"] = version
        return answer

    def wait_for_followers(self, version: int) -> bool:
        needed = self.settings.w - 1
        if needed <= 0:
            return True
        with self._cond:
            return self._cond.wait_for(
                lambda: sum(1 for p in self.follower_positions.values() if p >= version) >= needed,
                timeout=self.ack_timeout)

    # ---------- leader: serving the log ----------
    def fetch(self, req: Request) -> Response:
        if self.role != "leader":
            raise NotLeader(f"replica {self.replica_id} is not a leader", replica=self.replica_id)
        shard, follower = req.arg("shard"), req.arg("follower") or ""
        if shard != self.shard_id:
            raise ValidationError(f"this is the leader of {self.shard_id}, not of {shard}")
        idx = replica_index(self.shard_id, follower)
        if idx is None or idx > self.settings.n or follower == self.replica_id:
            raise ValidationError(f"unknown follower {follower!r}: expected {self.shard_id}-1 to "
                                  f"{self.shard_id}-{self.settings.n}, other than {self.replica_id}")
        try:
            after = int(req.arg("after") or "0")
            wait = min(float(req.arg("wait") or "0"), MAX_WAIT)
        except ValueError:
            raise ValidationError("after must be an integer and wait a number") from None
        if after < 0:
            raise ValidationError("after must not be negative")
        their_id = req.arg("log_id")
        if after > 0 and (their_id != self.log.log_id or after > self.log.last_version):
            reason = ("its position is past the leader's last entry" if their_id == self.log.log_id
                      else f"its log id {their_id} is not the leader's {self.log.log_id}")
            log.error("refusing %s at position %d: %s (different histories; nothing copied, not a confirmation)",
                      follower, after, reason)
            raise Conflict(f"log mismatch for {follower} at {after}: {reason}", "LOG_MISMATCH",
                           leader_last_version=self.log.last_version, leader_log_id=self.log.log_id)
        with self._cond:
            if self.follower_positions.get(follower) != after:
                self.follower_positions[follower] = after   # the confirmation (ADR 0010)
                self._cond.notify_all()
            self.follower_seen[follower] = time.time()
            if wait > 0:
                self._cond.wait_for(lambda: self.log.last_version > after or self._stop.is_set(), timeout=wait)
        entries = self.log.read_after(after, MAX_BATCH)
        return Response(200, {"log_id": self.log.log_id, "entries": entries,
                              "last_version": self.log.last_version})

    # ---------- follower: pulling the log ----------
    def follow_once(self, wait: Optional[float] = None) -> int:
        """One fetch-store-apply round. Returns the number of entries applied."""
        name = f"leader of {self.shard_id}"
        if not self.ready and self.catch_up_target is None:
            st = self.client.get(name, self.leader_url, "/internal/replication/status", log_call=False)
            self.catch_up_target = int(st.get("last_version", 0))
            log.info("empty log: catching up to the leader's version %d before registering", self.catch_up_target)
            self._check_ready()
        query = {"shard": self.shard_id, "follower": self.replica_id, "after": self.log.last_version,
                 "log_id": self.log.log_id, "wait": self.poll_wait if wait is None else wait}
        resp = self.client.get(name, self.leader_url, "/internal/replication/log", query,
                               timeout=(self.poll_wait if wait is None else wait) + 3.0, log_call=False)
        self.leader_reachable = True
        self.last_fetch_error = None
        self.leader_last_version = resp.get("last_version")
        entries = resp.get("entries") or []
        if entries:
            if self.log.log_id is None:
                self.log.adopt_id(resp["log_id"])
            self.log.append(entries)              # fsync: stored on this follower
            for e in entries:
                self.storage.apply(e)
            self.entries_received += len(entries)
        self._check_ready()
        return len(entries)

    def _check_ready(self) -> None:
        if not self.ready and self.catch_up_target is not None and self.log.last_version >= self.catch_up_target:
            self.ready = True
            log.info("caught up at version %d; registering with the coordinator", self.log.last_version)

    def _follow_loop(self) -> None:
        delay = 0.5
        while not self._stop.is_set():
            try:
                self.follow_once()
                delay = 0.5
                continue
            except Conflict as e:
                if self.last_fetch_error != str(e):
                    log.error("leader refused this replica's log: %s", e)
                self.last_fetch_error = str(e)
            except (KvError, OSError, ValueError) as e:
                self.leader_reachable = False
                if self.last_fetch_error is None:
                    log.warning("cannot fetch from leader %s: %s", self.leader_url, e)
                self.last_fetch_error = str(e)
            self._stop.wait(delay)
            delay = min(delay * 2, 5.0)

    # ---------- anti-entropy ----------
    def merkle_nodes(self, req: Request) -> Response:
        try:
            level = int(req.arg("level") or "0")
            nodes_arg = req.arg("nodes")
            nodes = [int(n) for n in nodes_arg.split(",") if n != ""] if nodes_arg else None
            return Response(200, merkle.node_hashes(self.storage, level, nodes))
        except ValueError as e:
            raise ValidationError(str(e)) from None

    def merkle_bucket(self, req: Request) -> Response:
        try:
            b = int(req.params["bucket"])
        except ValueError:
            raise ValidationError("bucket must be an integer") from None
        if not 0 <= b < len(self.storage.leaf_hashes()[0]):
            raise ValidationError("bucket out of range")
        return Response(200, {"bucket": b, "keys": self.storage.bucket_keys(b)})

    # ---------- registration / heartbeat ----------
    def heartbeat_once(self) -> bool:
        if not self.coordinator_url or not self.ready:
            return False
        payload: Dict[str, Any] = {"shard_id": self.shard_id, "replica_id": self.replica_id, "role": self.role,
                                   "url": self.advertise_url, "tables": self.storage.stats(),
                                   "status": self.status()}
        try:
            status, body = post_json(self.coordinator_url + "/cluster/shards", payload)
        except OSError as e:
            self._set_registered(False, f"coordinator unreachable: {e}")
            return False
        if status in (200, 201):
            if status == 201:
                log.info("registered with %s as %s (%s of %s)", self.coordinator_url, self.replica_id,
                         self.role, self.shard_id)
            self.last_heartbeat = time.time()
            self._set_registered(True, None)
            return True
        self._set_registered(False, f"coordinator answered {status}: {body}")
        return False

    def _set_registered(self, ok: bool, reason: Optional[str]) -> None:
        if ok != self.registered:
            if ok:
                log.info("heartbeats to %s succeed", self.coordinator_url)
            else:
                log.warning("not registered: %s", reason)
        self.registered = ok

    def _heartbeat_loop(self) -> None:
        delay = 0.5
        while not self._stop.is_set():
            if self.heartbeat_once():
                delay = self.heartbeat_seconds
            else:
                delay = min(max(delay * 2, 0.5), self.heartbeat_seconds)
            self._stop.wait(delay)

    def start(self) -> None:
        def run(target, name):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        if self.role == "follower":
            run(self._follow_loop, "replication")
        if self.coordinator_url:
            run(self._heartbeat_loop, "heartbeat")

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        for t in self._threads:
            t.join(timeout=2)
        self.log.close()
