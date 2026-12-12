#!/usr/bin/env python3
"""Small operator tool for the M4 cluster; Python standard library only.

Runs on the bench host (Session Manager) or locally. The coordinator URL comes
from --url or $KV_COORDINATOR_URL (set on the bench host by /etc/profile.d/kvstore.sh).

  kvctl.py status                     replicas of every shard: role, state, versions, lag, reads
  kvctl.py wait 2 3 --timeout 60      wait until 2 shards each have a leader and 3 replicas up
  kvctl.py fill  demo 300             create table "demo" if missing, write keys k000..k299
  kvctl.py check demo 300             read k000..k299 back; counts 200 / 404 / 503, wrong values
  kvctl.py keys-on shard-a demo 5     5 keys of table "demo" that live on shard-a
  kvctl.py divergence                 Merkle comparison of every follower with its leader
  kvctl.py write demo k007 hello      one PUT, prints status, X-Kv-Version and the body
  kvctl.py lww demo k-lww             M4: two writers out of order; the newer timestamp must win
  kvctl.py metrics                    M4: what the monitor sees (/cluster/metrics): up, lag, items, requests

Exit status 1 when a check finds a problem (a 503, a wrong value, a divergence).
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote, urlsplit


class Api:
    def __init__(self, url: str) -> None:
        u = urlsplit(url)
        if u.scheme != "http" or not u.hostname:
            sys.exit(f"coordinator URL must look like http://10.20.10.5:8080, got {url!r}")
        self.host, self.port = u.hostname, u.port or 80
        self.conn: Optional[http.client.HTTPConnection] = None

    def __call__(self, method: str, path: str, body: Any = None,
                 headers: Optional[Dict[str, str]] = None) -> Tuple[int, Any, Dict[str, str]]:
        data = None if body is None else json.dumps(body).encode()
        h = dict(headers or {})
        if data is not None:
            h["Content-Type"] = "application/json"
        for attempt in (1, 2):
            try:
                if self.conn is None:
                    self.conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
                self.conn.request(method, path, data, h)
                r = self.conn.getresponse()
                raw = r.read()
                parsed = json.loads(raw) if raw else None
                return r.status, parsed, {k.lower(): v for k, v in r.getheaders()}
            except (OSError, http.client.HTTPException) as e:
                self.conn = None
                if attempt == 2:
                    return 0, {"error": {"code": "NO_ANSWER", "message": str(e)}}, {}
        raise AssertionError("unreachable")


def item_path(table: str, key: str) -> str:
    return f"/tables/{quote(table, safe='')}/items/{quote(key, safe='')}"


def ensure_table(api: Api, table: str) -> None:
    st, body, _ = api("POST", "/tables", {"name": table, "partition_key": {"name": "id", "type": "S"}})
    if st not in (201, 409):
        sys.exit(f"cannot create table {table}: {st} {body}")


def cmd_status(api: Api, a: argparse.Namespace) -> int:
    st, body, _ = api("GET", "/cluster/shards")
    if st != 200:
        print(st, body)
        return 1
    _, q, _ = api("GET", "/cluster/quorum")
    asked = (q or {}).get("asked", {})
    qs = body.get("quorum", {})
    print(f"N={qs.get('n')} W={qs.get('w')} R={qs.get('r')}  ring version {body.get('ring_version')}")
    fmt = "{:<10} {:<11} {:<9} {:<6} {:>8} {:>5} {:>8} {:>9} {:>11}  {}"
    print(fmt.format("shard", "replica", "role", "state", "last_v", "lag", "items", "reads", "log_MB", "notes"))
    problems = 0 if body.get("shards") else 1     # no shard registered is not a healthy cluster
    for s in body.get("shards", []):
        if len(s["replicas"]) < qs.get("n", 3):
            problems += 1
        for r in s["replicas"]:
            rep = r.get("replication") or {}
            if r["role"] == "leader":
                lags = rep.get("follower_lag", {})
                lag = max(lags.values()) if lags else 0
                secs = rep.get("follower_lag_seconds", {})
                note = "followers " + ", ".join(f"{k}@{v}" + (f" ({secs[k]:.1f} s behind)" if secs.get(k) else "")
                                                for k, v in sorted(rep.get("follower_positions", {}).items()))
                note += f"; unconfirmed writes {rep.get('writes_unconfirmed', 0)}"
            else:
                lag = rep.get("lag", "?")
                note = f"received {rep.get('entries_received', 0)} since start"
                if rep.get("last_fetch_error"):
                    note += "; ERROR " + rep["last_fetch_error"][:80]
            if r["state"] != "up":
                problems += 1
            print(fmt.format(s["shard_id"], r["replica_id"], r["role"], r["state"], rep.get("last_version", "?"),
                             lag, r.get("items", "?"), asked.get(r["replica_id"], 0),
                             round(rep.get("log_bytes", 0) / 1e6, 1), note))
        missing = qs.get("n", 3) - len(s["replicas"])
        if missing > 0:
            print(f"{s['shard_id']:<10} {missing} replica(s) not registered")
    if q:
        print(f"quorum reads: hedged {q.get('hedged', 0)}, failed answers {q.get('failed', {})}")
    return 1 if problems else 0


def cmd_wait(api: Api, a: argparse.Namespace) -> int:
    """Wait until the coordinator lists `shards` shards, each with a leader and
    `replicas` replicas in state up. Writes or reads before that can hit a ring
    that does not contain every shard yet (M3 AI critique, R1)."""
    deadline = time.time() + a.timeout
    seen = ""
    while True:
        st, body, _ = api("GET", "/cluster/shards")
        shards = body.get("shards", []) if st == 200 and isinstance(body, dict) else []
        ready = [s for s in shards if s.get("leader")
                 and sum(1 for r in s.get("replicas", []) if r.get("state") == "up") >= a.replicas]
        seen = ", ".join(f"{s['shard_id']}:{len(s.get('replicas', []))}" for s in shards) or "none"
        if len(ready) >= a.shards:
            print(f"ready: {seen}")
            return 0
        if time.time() > deadline:
            print(f"not ready after {a.timeout} s; registered replicas per shard: {seen}")
            return 1
        time.sleep(1)


def cmd_fill(api: Api, a: argparse.Namespace) -> int:
    ensure_table(api, a.table)
    codes: Dict[int, int] = {}
    t0 = time.time()
    for i in range(a.count):
        key = f"{a.prefix}{i:03d}"
        st, body, _ = api("PUT", item_path(a.table, key), {"attributes": {"value": f"{a.value}-{key}", "n": i}})
        codes[st] = codes.get(st, 0) + 1
        if st not in (200, 201) and a.verbose:
            print(key, st, body)
    print(f"PUT {a.count} keys in {time.time() - t0:.1f} s: " + ", ".join(f"{k}: {v}" for k, v in sorted(codes.items())))
    return 0 if set(codes) <= {200, 201} else 1


def cmd_check(api: Api, a: argparse.Namespace) -> int:
    codes: Dict[int, int] = {}
    wrong = 0
    for i in range(a.count):
        key = f"{a.prefix}{i:03d}"
        st, body, _ = api("GET", item_path(a.table, key))
        codes[st] = codes.get(st, 0) + 1
        if st == 200 and body["attributes"].get("value") != f"{a.value}-{key}":
            wrong += 1
            if a.verbose:
                print("wrong value", key, body)
        elif st != 200 and a.verbose:
            print(key, st, body)
    print(f"GET {a.count} keys: " + ", ".join(f"{k}: {v}" for k, v in sorted(codes.items())) + f"; wrong values: {wrong}")
    return 0 if set(codes) == {200} and not wrong else 1


def cmd_keys_on(api: Api, a: argparse.Namespace) -> int:
    ensure_table(api, a.table)
    found = []
    for i in range(10000):
        key = f"{a.prefix}{i:03d}"
        st, body, _ = api("GET", f"/cluster/route?table={quote(a.table)}&pk={quote(key)}")
        if st == 200 and body.get("shard_id") == a.shard:
            found.append(key)
            if len(found) == a.count:
                break
    print(" ".join(found))
    return 0 if found else 1


def cmd_divergence(api: Api, a: argparse.Namespace) -> int:
    st, body, _ = api("GET", "/cluster/shards")
    shards = [a.shard] if a.shard else [s["shard_id"] for s in body.get("shards", [])]
    bad = 0
    for sid in shards:
        st, d, _ = api("GET", f"/cluster/shards/{sid}/divergence")
        if st != 200:
            print(sid, st, d)
            bad += 1
            continue
        print(f"{sid}: reference {d['reference']}, last versions {d.get('last_versions')}")
        for rid, r in sorted(d["replicas"].items()):
            if "error" in r:
                print(f"  {rid}: ERROR {r['error']}")
                bad += 1
            elif r["equal"]:
                print(f"  {rid}: same data as {d['reference']} ({r['requests']} requests)")
            else:
                bad += 1
                print(f"  {rid}: DIFFERENT, buckets {r['differing_buckets'][:10]}, {r.get('keys_total', 0)} key(s), "
                      f"{r['requests']} requests")
                for k in r["keys"][:10]:
                    print(f"      {k['table']}/{k['pk']}{'/' + k['sk'] if k['sk'] else ''}: "
                          f"{d['reference']} {k['reference']} vs {rid} {k['replica']}")
    return 1 if bad else 0


def cmd_write(api: Api, a: argparse.Namespace) -> int:
    ensure_table(api, a.table)
    st, body, h = api("PUT", item_path(a.table, a.key), {"attributes": {"value": a.value}})
    print(st, "version", h.get("x-kv-version"), json.dumps(body))
    return 0 if st in (200, 201) else 1


def cmd_lww(api: Api, a: argparse.Namespace) -> int:
    """Two clients write one key; the one with the later timestamp arrives
    first. Last-Write-Wins (ADR 0017) must keep the later timestamp's value."""
    ensure_table(api, a.table)
    now = int(time.time() * 1000)
    path = item_path(a.table, a.key)
    st, body, h = api("PUT", path, {"attributes": {"value": "B (timestamp now)"}}, {"X-Kv-Timestamp": str(now)})
    print(f"writer B, X-Kv-Timestamp {now}:        {st}  X-Kv-Version {h.get('x-kv-version')}  "
          f"X-Kv-Timestamp {h.get('x-kv-timestamp')}")
    st2, body2, h2 = api("PUT", path, {"attributes": {"value": "A (timestamp 5 s earlier)"}},
                         {"X-Kv-Timestamp": str(now - 5000)})
    print(f"writer A, X-Kv-Timestamp {now - 5000}: {st2}  X-Kv-Conflict {h2.get('x-kv-conflict')}  "
          f"winner {json.dumps((body2 or {}).get('winner'))}")
    st3, body3, h3 = api("GET", path)
    value = (body3 or {}).get("attributes", {}).get("value")
    print(f"read: {st3} {value!r}  X-Kv-Version {h3.get('x-kv-version')}  X-Kv-Timestamp {h3.get('x-kv-timestamp')}")
    ok = st in (200, 201) and h2.get("x-kv-conflict") == "lost" and value == "B (timestamp now)"
    print("LWW: " + ("the later timestamp won" if ok else "UNEXPECTED"))
    return 0 if ok else 1


def cmd_metrics(api: Api, a: argparse.Namespace) -> int:
    st, body, _ = api("GET", "/cluster/metrics")
    if st != 200:
        print(st, body)
        return 1
    print(f"{'node':<12} {'up':<4} {'state':<6} {'requests since start':>21}")
    coord = body.get("coordinator", {})
    total = sum(r["count"] for r in coord.get("requests", []))
    print(f"{'coordinator':<12} {'yes':<4} {'up':<6} {total:>21}")
    down = 0
    for rid, r in sorted(body.get("replicas", {}).items()):
        n = sum(x["count"] for x in (r.get("metrics") or {}).get("requests", []))
        down += 0 if r.get("up") else 1
        print(f"{rid:<12} {'yes' if r.get('up') else 'NO':<4} {r.get('state', '?'):<6} {n:>21}"
              + (f"  {r['error'][:60]}" if r.get("error") else ""))
    for sid, s in sorted(body.get("shards", {}).items()):
        lag = ", ".join(f"{k} {v:.1f} s" for k, v in sorted((s.get("follower_lag_seconds") or {}).items()))
        print(f"{sid}: replicas up {s.get('replicas_up')}/{s.get('replicas')}, items {s.get('items')}, "
              f"requests routed {s.get('requests')}, follower lag: {lag or '-'}")
    return 1 if down else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="kvctl.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default=os.environ.get("KV_COORDINATOR_URL", "http://127.0.0.1:8080"))
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sp = sub.add_parser("wait")
    sp.add_argument("shards", type=int)
    sp.add_argument("replicas", type=int)
    sp.add_argument("--timeout", type=int, default=60)
    for name in ("fill", "check"):
        sp = sub.add_parser(name)
        sp.add_argument("table")
        sp.add_argument("count", type=int)
        sp.add_argument("--prefix", default="k")
        sp.add_argument("--value", default="v1")
    sp = sub.add_parser("keys-on")
    sp.add_argument("shard")
    sp.add_argument("table")
    sp.add_argument("count", type=int, nargs="?", default=5)
    sp.add_argument("--prefix", default="k")
    sp = sub.add_parser("divergence")
    sp.add_argument("shard", nargs="?")
    sp = sub.add_parser("write")
    sp.add_argument("table")
    sp.add_argument("key")
    sp.add_argument("value")
    sp = sub.add_parser("lww")
    sp.add_argument("table")
    sp.add_argument("key")
    sub.add_parser("metrics")
    a = p.parse_args(argv)
    api = Api(a.url)
    return {"status": cmd_status, "wait": cmd_wait, "fill": cmd_fill, "check": cmd_check, "keys-on": cmd_keys_on,
            "divergence": cmd_divergence, "write": cmd_write, "lww": cmd_lww,
            "metrics": cmd_metrics}[a.cmd](api, a)


if __name__ == "__main__":
    sys.exit(main())
