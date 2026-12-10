"""Shard node: stores records in memory and serves the internal API.

At start it registers with the coordinator and then repeats the registration
every `heartbeat_seconds` (design.md, "Shard registration"). Registration is
idempotent on the coordinator, so the same call is both "join" and "I am
alive", and a restarted coordinator learns about the shard again on the next
beat.
"""
from __future__ import annotations

import logging
import platform
import threading
import time
from typing import Any, Dict, Optional

from .client import post_json
from .httpserver import Request, Response, Router
from .storage import Storage, apply

log = logging.getLogger("kvstore.shard")


class ShardNode:
    def __init__(self, shard_id: str, advertise_url: str, coordinator_url: Optional[str],
                 version: str = "dev", heartbeat_seconds: float = 5.0) -> None:
        self.shard_id = shard_id
        self.advertise_url = advertise_url
        self.coordinator_url = coordinator_url.rstrip("/") if coordinator_url else None
        self.version = version
        self.heartbeat_seconds = heartbeat_seconds
        self.started = time.time()
        self.storage = Storage()
        self.registered = False
        self.last_heartbeat: Optional[float] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.router = Router()
        self.router.add("GET", "/health", self.health)
        self.router.add("POST", "/internal/{op}", self.internal)

    def health(self, req: Request) -> Response:
        stats = self.storage.stats()
        return Response(200, {
            "status": "ok", "role": "shard", "shard_id": self.shard_id, "version": self.version,
            "python_version": platform.python_version(),
            "uptime_seconds": round(time.time() - self.started, 1),
            "registered": self.registered, "coordinator_url": self.coordinator_url,
            "advertise_url": self.advertise_url,
            "last_heartbeat": self.last_heartbeat, "tables": stats, "items": sum(stats.values()),
        })

    def internal(self, req: Request) -> Response:
        return Response(200, apply(self.storage, req.params["op"], req.json()))

    # ---------- registration / heartbeat ----------
    def heartbeat_once(self) -> bool:
        if not self.coordinator_url:
            return False
        payload: Dict[str, Any] = {"shard_id": self.shard_id, "url": self.advertise_url,
                                   "tables": self.storage.stats()}
        try:
            status, body = post_json(self.coordinator_url + "/cluster/shards", payload)
        except OSError as e:
            self._set_registered(False, f"coordinator unreachable: {e}")
            return False
        if status in (200, 201):
            if status == 201:
                log.info("registered with %s as %s (ring version %s)",
                         self.coordinator_url, self.shard_id, body.get("ring_version"))
            self.last_heartbeat = time.time()
            self._set_registered(True, None)
            return True
        self._set_registered(False, f"coordinator answered {status}: {body}")
        return False

    def _set_registered(self, ok: bool, reason: Optional[str]) -> None:
        # Log on state changes only, not on every failed beat.
        if ok != self.registered:
            if ok:
                log.info("heartbeats to %s succeed", self.coordinator_url)
            else:
                log.warning("not registered: %s", reason)
        self.registered = ok

    def _loop(self) -> None:
        delay = 0.5
        while not self._stop.is_set():
            if self.heartbeat_once():
                delay = self.heartbeat_seconds
            else:
                delay = min(max(delay * 2, 0.5), self.heartbeat_seconds)  # quick first retries
            self._stop.wait(delay)

    def start_heartbeat(self) -> None:
        if self.coordinator_url and self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="heartbeat", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
