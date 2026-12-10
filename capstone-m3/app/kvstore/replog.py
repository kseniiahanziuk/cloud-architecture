"""Replication log: an append-only file on the replica's own disk (ADR 0011).

One line per entry:

    <crc32 of the JSON, 8 hex digits> <entry as compact JSON>\\n

The entry's "v" is its version and its line number: versions start at 1 and
have no gaps. append() writes a batch of lines with one write() and one
fsync(), and only returns after fsync(); an entry counts as stored (and may
be confirmed to the leader) only then.

Start-up (open): every line is read and checked. A bad *last* line is the
remains of a write cut off by a crash; it was never confirmed, so it is cut
off the file. A bad line anywhere else, or a version out of sequence, means
the file is damaged: LogCorrupted, and the node refuses to start.

Log ID (file "<log>.id"): a random ID created by the leader with its first
entry and copied by a follower that starts with an empty log. Two logs with
the same ID share one history, so version 57 is the same write in both. A
leader refuses a follower with another ID (LOG_MISMATCH, replica.py): copying
on top of a different history would give two writes one version number.

Reading entries after a position: the last RECENT entries are kept in memory
(what followers ask for in normal operation); older ones are read from the
file through an index of line offsets (a follower that was down for long).
"""
from __future__ import annotations

import collections
import json
import logging
import os
import threading
import uuid
import zlib
from typing import Any, Callable, Deque, Dict, List, Optional

log = logging.getLogger("kvstore.log")

Entry = Dict[str, Any]
RECENT = 10000


class LogCorrupted(Exception):
    pass


def encode(entry: Entry) -> bytes:
    body = json.dumps(entry, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return b"%08x " % zlib.crc32(body) + body + b"\n"


def decode(line: bytes) -> Optional[Entry]:
    """The entry, or None if the line is incomplete or its checksum is wrong."""
    if not line.endswith(b"\n") or len(line) < 10 or line[8:9] != b" ":
        return None
    body = line[9:-1]
    try:
        if int(line[:8], 16) != zlib.crc32(body):
            return None
        entry = json.loads(body)
    except ValueError:
        return None
    return entry if isinstance(entry, dict) and isinstance(entry.get("v"), int) else None


class ReplicationLog:
    def __init__(self, directory: str, name: str = "replication.log") -> None:
        os.makedirs(directory, exist_ok=True)
        self.path = os.path.join(directory, name)
        self.id_path = self.path + ".id"
        self._lock = threading.Lock()
        self._offsets: List[int] = []                 # byte offset of version i+1
        self._recent: Deque[Entry] = collections.deque(maxlen=RECENT)
        self.last_version = 0
        self.log_id: Optional[str] = None
        self.dropped_tail = False                      # a cut-off last line was removed at start
        self._f = None

    # ---------- start-up ----------
    def open(self, apply: Callable[[Entry], None]) -> int:
        """Read and check the whole file, call apply(entry) for each entry in
        order, open it for appending. Returns the number of entries."""
        size = os.path.getsize(self.path) if os.path.exists(self.path) else 0
        good_end = 0
        with open(self.path, "ab+") as f:
            f.seek(0)
            pending_bad: Optional[int] = None
            pos = 0
            for line in f:
                entry = decode(line)
                if entry is None or entry["v"] != self.last_version + 1:
                    if pending_bad is not None:
                        raise LogCorrupted(f"{self.path}: damaged line at byte {pending_bad}, followed by more lines")
                    pending_bad = pos
                    pos += len(line)
                    continue
                if pending_bad is not None:
                    raise LogCorrupted(f"{self.path}: damaged line at byte {pending_bad} in the middle of the log")
                apply(entry)
                self._offsets.append(pos)
                self._recent.append(entry)
                self.last_version = entry["v"]
                pos += len(line)
                good_end = pos
            if pending_bad is not None:
                log.warning("%s: last line (byte %d) is incomplete or damaged; cut off (it was never confirmed)",
                            self.path, pending_bad)
                f.truncate(good_end)
                f.flush()
                os.fsync(f.fileno())
                self.dropped_tail = True
        if self.last_version == 0:
            if os.path.exists(self.id_path):
                os.remove(self.id_path)   # an ID belongs to a history; an empty log has none
        elif os.path.exists(self.id_path):
            with open(self.id_path, encoding="utf-8") as f:
                self.log_id = f.read().strip() or None
        self._f = open(self.path, "ab")
        log.info("%s: %d entries, %d bytes, log id %s", self.path, self.last_version, size, self.log_id)
        return self.last_version

    def close(self) -> None:
        with self._lock:
            if self._f is not None:
                self._f.close()
                self._f = None

    # ---------- log ID ----------
    def _write_id(self, log_id: str) -> None:
        tmp = self.id_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(log_id + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.id_path)
        self.log_id = log_id

    def ensure_id(self) -> str:
        """Leader: create the ID with the first entry."""
        if self.log_id is None:
            self._write_id(uuid.uuid4().hex)
        return self.log_id  # type: ignore[return-value]

    def adopt_id(self, log_id: str) -> None:
        """Follower with an empty log: take the leader's ID."""
        if self.last_version != 0:
            raise ValueError("only an empty log can adopt an ID")
        self._write_id(log_id)

    # ---------- appending ----------
    def append(self, entries: List[Entry]) -> None:
        """Write entries (consecutive versions after last_version), fsync, then
        make them visible to readers. Raises ValueError on a gap."""
        if not entries:
            return
        with self._lock:
            expected = self.last_version + 1
            for e in entries:
                if e.get("v") != expected:
                    raise ValueError(f"log {self.path}: expected version {expected}, got {e.get('v')}")
                expected += 1
            data = [encode(e) for e in entries]
            pos = self._f.tell()
            self._f.write(b"".join(data))
            self._f.flush()
            os.fsync(self._f.fileno())
            for e, line in zip(entries, data):
                self._offsets.append(pos)
                pos += len(line)
                self._recent.append(e)
            self.last_version = entries[-1]["v"]

    # ---------- reading after a position ----------
    def read_after(self, after: int, limit: int) -> List[Entry]:
        with self._lock:
            last = self.last_version
            if after >= last:
                return []
            first_recent = self._recent[0]["v"] if self._recent else last + 1
            if after + 1 >= first_recent:
                start = after + 1 - first_recent
                return [self._recent[i] for i in range(start, min(start + limit, len(self._recent)))]
            offset = self._offsets[after]
            count = min(limit, last - after)
        out: List[Entry] = []
        with open(self.path, "rb") as f:
            f.seek(offset)
            for _ in range(count):
                entry = decode(f.readline())
                if entry is None:
                    raise LogCorrupted(f"{self.path}: unreadable entry after version {after + len(out)}")
                out.append(entry)
        return out

    def size_bytes(self) -> int:
        try:
            return os.path.getsize(self.path)
        except OSError:
            return 0

    def describe(self) -> Dict[str, Any]:
        return {"path": self.path, "log_id": self.log_id, "last_version": self.last_version,
                "bytes": self.size_bytes()}
