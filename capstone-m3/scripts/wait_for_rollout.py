"""Wait until every node reports the deployed version (ADR 0008, step 6).

  python3 scripts/wait_for_rollout.py --bucket B --version SHA --since EPOCH \
      --nodes coordinator,shard-a-1,...,bench --shards 2 --replicas 3 [--timeout 600]

A node passes when s3://B/status/<node>.json has the version, a report time
at or after --since (so an old report of the same version does not count) and
"healthy": true. A replica must also be registered with the coordinator (an
empty follower registers only after catching up with its leader). The
coordinator must list --shards shards, each with a leader and --replicas
replicas in state "up".
Reads S3 through the AWS CLI, so it needs no Python packages. Writes a table
to $GITHUB_STEP_SUMMARY when it is set. On timeout it prints the log tail of
every node that did not pass and exits 1.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time


def s3_text(aws: str, bucket: str, key: str) -> str:
    r = subprocess.run([aws, "s3", "cp", "--only-show-errors", f"s3://{bucket}/{key}", "-"],
                       capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def evaluate(node: str, status: dict, version: str, since: int, shards: int, replicas: int = 3) -> str:
    """Empty string if the node passes, otherwise the reason."""
    if not status:
        return "no status file yet"
    if status.get("version") != version:
        return f"runs {status.get('version')}"
    if int(status.get("reported_at", 0)) < since:
        return "status older than this deploy"
    if not status.get("healthy"):
        return "service not healthy"
    health = status.get("health") or {}
    if node == "coordinator":
        listed = health.get("shards") or []
        if len(listed) < shards:
            return f"{len(listed)}/{shards} shards registered ({', '.join(s['shard_id'] for s in listed) or 'none'})"
        for s in listed:
            up = [r["replica_id"] for r in s.get("replicas", []) if r.get("state") == "up"]
            if not s.get("leader"):
                return f"{s['shard_id']} has no leader registered"
            if len(up) < replicas:
                return f"{s['shard_id']}: {len(up)}/{replicas} replicas up ({', '.join(up) or 'none'})"
    elif health.get("role") == "shard" and not health.get("registered"):
        rep = health.get("replication") or {}
        if not rep.get("ready"):
            return f"catching up with its leader ({rep.get('last_version')} of {rep.get('catch_up_target')})"
        return "not registered with the coordinator yet"
    return ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--since", type=int, required=True)
    ap.add_argument("--nodes", required=True)
    ap.add_argument("--shards", type=int, default=2)
    ap.add_argument("--replicas", type=int, default=3)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--interval", type=int, default=15)
    ap.add_argument("--aws", default="aws")
    a = ap.parse_args(argv)
    nodes = [n for n in a.nodes.split(",") if n]

    deadline = time.time() + a.timeout
    reasons = {}
    while True:
        statuses = {}
        for n in nodes:
            raw = s3_text(a.aws, a.bucket, f"status/{n}.json")
            try:
                statuses[n] = json.loads(raw) if raw else {}
            except ValueError:
                statuses[n] = {}
        reasons = {n: evaluate(n, statuses[n], a.version, a.since, a.shards, a.replicas) for n in nodes}
        waiting = {n: r for n, r in reasons.items() if r}
        print(time.strftime("%H:%M:%S"), "waiting for:" if waiting else "all nodes on", 
              ", ".join(f"{n} ({r})" for n, r in waiting.items()) or a.version, flush=True)
        if not waiting or time.time() > deadline:
            break
        time.sleep(a.interval)

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as f:
            f.write(f"### Rollout of `{a.version}`\n\n| node | instance | result |\n|---|---|---|\n")
            for n in nodes:
                st = statuses.get(n) or {}
                f.write(f"| {n} | {st.get('instance_id', '?')} | {reasons[n] or 'ok'} |\n")
    failed = [n for n, r in reasons.items() if r]
    for n in failed:
        print(f"\n----- last log lines of {n} (s3://{a.bucket}/status/{n}.log) -----")
        print("\n".join(s3_text(a.aws, a.bucket, f"status/{n}.log").splitlines()[-40:]) or "(no log uploaded)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
