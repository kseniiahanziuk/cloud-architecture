"""Wait until every node reports the deployed version (ADR 0008, step 6).

  python3 scripts/wait_for_rollout.py --bucket B --version SHA --since EPOCH \
      --nodes coordinator,shard-a,shard-b,bench --shards 2 [--timeout 600]

A node passes when s3://B/status/<node>.json has the version, a report time
at or after --since (so an old report of the same version does not count) and
"healthy": true. The coordinator must also list --shards shards in state "up".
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


def evaluate(node: str, status: dict, version: str, since: int, shards: int) -> str:
    """Empty string if the node passes, otherwise the reason."""
    if not status:
        return "no status file yet"
    if status.get("version") != version:
        return f"runs {status.get('version')}"
    if int(status.get("reported_at", 0)) < since:
        return "status older than this deploy"
    if not status.get("healthy"):
        return "service not healthy"
    if node == "coordinator":
        listed = (status.get("health") or {}).get("shards") or []
        up = [s["shard_id"] for s in listed if s.get("state") == "up"]
        if len(up) < shards:
            return f"{len(up)}/{shards} shards registered ({', '.join(up) or 'none'})"
    return ""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--since", type=int, required=True)
    ap.add_argument("--nodes", required=True)
    ap.add_argument("--shards", type=int, default=2)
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
        reasons = {n: evaluate(n, statuses[n], a.version, a.since, a.shards) for n in nodes}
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
