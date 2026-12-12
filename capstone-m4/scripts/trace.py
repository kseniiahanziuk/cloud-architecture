#!/usr/bin/env python3
"""Follow one request through the nodes by its trace ID (M4, ADR 0018).

Every node writes one JSON line per request it served (kind=request) and per
call it made to another node (kind=call), each with the trace ID. On AWS
report-status.sh uploads the last lines of every node's log every 30 s to
s3://<bucket>/status/<node>.jsonl.gz; locally run_local.sh writes them to a
directory.

  trace.py <trace-id>                       from S3 (bucket from the capstone-ArtifactBucket export)
  trace.py --bucket B <trace-id>
  trace.py --dir /tmp/kvstore-local.X/logs <trace-id>
  trace.py --slowest 10                     the 10 slowest coordinator requests in the logs, with trace IDs
  trace.py --errors 10                      the last 10 coordinator requests answered 5xx

Python 3 standard library and the AWS CLI (in CloudShell both are there).
"""
from __future__ import annotations

import argparse
import glob
import gzip
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List


def aws(*args: str) -> str:
    r = subprocess.run(["aws", *args], capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("aws " + " ".join(args) + " failed: " + r.stderr.strip())
    return r.stdout


def lines_from_s3(bucket: str) -> Iterable[Dict[str, Any]]:
    listing = aws("s3", "ls", f"s3://{bucket}/status/")
    names = [l.split()[-1] for l in listing.splitlines() if l.strip().endswith(".jsonl.gz")]
    if not names:
        sys.exit(f"no status/*.jsonl.gz in s3://{bucket}/ yet (report-status.sh uploads them every 30 s)")
    for name in names:
        raw = subprocess.run(["aws", "s3", "cp", "--only-show-errors", f"s3://{bucket}/status/{name}", "-"],
                             capture_output=True).stdout
        try:
            text = gzip.decompress(raw).decode("utf-8", "replace")
        except OSError:
            continue
        yield from parse(io.StringIO(text))


def lines_from_dir(path: str) -> Iterable[Dict[str, Any]]:
    for name in sorted(glob.glob(os.path.join(path, "*.jsonl*"))):
        opener = gzip.open if name.endswith(".gz") else open
        with opener(name, "rt", encoding="utf-8", errors="replace") as f:
            yield from parse(f)


def parse(f: Iterable[str]) -> Iterable[Dict[str, Any]]:
    for line in f:
        line = line.strip()
        if line.startswith("{"):
            try:
                yield json.loads(line)
            except ValueError:
                continue


def ts(line: Dict[str, Any]) -> datetime:
    return datetime.strptime(line["ts"], "%Y-%m-%dT%H:%M:%S.%fZ")


def start(line: Dict[str, Any]) -> datetime:
    """When the request or call started: start_us (microseconds) if the line has
    it, else the line's time (its end) minus its duration."""
    if line.get("start_us"):
        return datetime(1970, 1, 1) + timedelta(microseconds=int(line["start_us"]))
    return ts(line) - timedelta(milliseconds=float(line.get("ms") or 0))


def describe(l: Dict[str, Any]) -> str:
    who = l.get("node") or l.get("role") or "?"
    if l.get("kind") == "request":
        extra = " agent" if l.get("agent") else ""
        err = f" {l['error']}" if l.get("error") else ""
        return f"{who:<12} served  {l.get('method')} {l.get('path')} -> {l.get('status')}{err} in {l.get('ms')} ms{extra}"
    if l.get("kind") == "call":
        return f"{who:<12} called  {l.get('target')}: {l.get('method')} {l.get('path')} -> {l.get('status')} in {l.get('ms')} ms"
    return f"{who:<12} {l.get('level')}  {l.get('msg')}"


def main(argv: List[str] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("trace_id", nargs="?")
    ap.add_argument("--bucket")
    ap.add_argument("--dir")
    ap.add_argument("--slowest", type=int)
    ap.add_argument("--errors", type=int)
    a = ap.parse_args(argv)
    if not a.trace_id and not a.slowest and not a.errors:
        ap.error("give a trace ID, --slowest N or --errors N")
    if a.dir:
        lines = list(lines_from_dir(a.dir))
    else:
        bucket = a.bucket or aws("cloudformation", "list-exports", "--query",
                                 "Exports[?Name=='capstone-ArtifactBucket'].Value", "--output", "text").strip()
        lines = list(lines_from_s3(bucket))
    coord = [l for l in lines if l.get("kind") == "request" and l.get("role") == "coordinator"]
    if a.slowest or a.errors:
        if a.slowest:
            picked = sorted(coord, key=lambda l: -float(l.get("ms", 0)))[:a.slowest]
        else:
            picked = sorted((l for l in coord if int(l.get("status", 0)) >= 500), key=ts)[-a.errors:]
        for l in picked:
            print(f"{l['ts']}  {l.get('trace_id', '-'):<24} {l.get('method')} {l.get('path')} -> {l.get('status')} "
                  f"{l.get('ms')} ms")
        print(f"({len(coord)} coordinator requests in the logs, {lines[0]['ts'] if lines else '-'} onwards)")
        return 0
    found = sorted((l for l in lines if l.get("trace_id") == a.trace_id), key=lambda l: (start(l), -float(l.get("ms") or 0)))
    if not found:
        print(f"trace {a.trace_id} not found in {len(lines)} log lines. On AWS the logs reach S3 up to 30 s late, "
              f"and only the last lines of each node are uploaded; try again, or pick one with --slowest.")
        return 1
    t0 = start(found[0])
    print(f"trace {a.trace_id}: {len(found)} lines on {len({l.get('node') for l in found})} node(s); "
          f"started {found[0]['ts'][:19]} UTC")
    print("   start of each request or call, relative to the first one")
    for l in found:
        off = (start(l) - t0).total_seconds() * 1000
        print(f"+{off:7.1f} ms  {describe(l)}")
    print("Offsets between different nodes depend on their clocks (NTP keeps them within a few milliseconds).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
