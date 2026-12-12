"""Monitor: from the cluster's metrics to CloudWatch (M4; ADRs 0013, 0014, 0016).

Runs on the bench host, the only instance with a route to the internet (the
coordinator and the replicas are in private subnets that reach only S3). Once
a minute it asks the coordinator for GET /cluster/metrics (the coordinator's
own counters, every replica's /metrics and the cluster view), takes the
difference to the previous answer of each node (obs.delta) and sends what
happened in that minute to CloudWatch with `aws cloudwatch put-metric-data`
(the AWS CLI is on the instance; LabRole may call PutMetricData).

Namespace CapstoneKV (default), dimensions and units (ADR 0013):

  RequestCount   Node=coordinator, Op=read|write    Count       requests that minute
  ErrorCount     Node=coordinator, Op=read|write    Count       of them answered 5xx
  LatencyP50/P95/P99  Node=coordinator, Op=read|write  Milliseconds (only when there were requests)
  NodeUp         Node=coordinator|shard-a-1|...     None        1 up, 0 down
  RequestCount   Node=<replica>, Op=replica         Count       record operations served
  LatencyP99     Node=<replica>, Op=replica         Milliseconds
  ReplicationLagSeconds  Replica=<follower>         Seconds     age of the oldest entry it lacks
  ShardItems     Shard=<shard>                      Count       live records (leader's count)
  ShardRequests  Shard=<shard>                      Count       coordinator requests routed there
  ReplicasUp     Shard=<shard>                      Count

read = GET, HEAD and partition queries of items; write = PUT, PATCH, DELETE.
When the coordinator does not answer, only NodeUp{coordinator} = 0 is sent;
the coordinator alarm also fires when nothing arrives (FILL(m, 0), so a dead
monitor is noticed too).
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from . import obs

log = logging.getLogger("kvstore.monitor")

GROUPS = {"read": ("get", "exists", "query"), "write": ("put", "update", "delete")}
REPLICA_OPS = tuple("replica_" + op for op in ("get", "exists", "query", "put", "update", "delete", "drop_table"))
QUANTILES = (("LatencyP50", 0.50), ("LatencyP95", 0.95), ("LatencyP99", 0.99))
Datum = Dict[str, Any]


def datum(name: str, value: float, unit: str, **dims: str) -> Datum:
    return {"MetricName": name, "Value": float(value), "Unit": unit,
            "Dimensions": [{"Name": k, "Value": v} for k, v in dims.items()]}


def _group(d: Dict[str, Any], ops: Tuple[str, ...]) -> Tuple[int, int, List[int]]:
    """(requests, 5xx answers, merged latency bucket counts) of these ops."""
    requests = sum(r["count"] for r in d["requests"] if r["op"] in ops)
    errors = sum(r["count"] for r in d["requests"] if r["op"] in ops and r["status"] >= 500)
    counts = obs.merge_counts([h for op, h in d["latency"].items() if op in ops])
    return requests, errors, counts


def build(cluster: Optional[Dict[str, Any]], prev: Dict[str, Any]) -> Tuple[List[Datum], Dict[str, Any]]:
    """Metric data for one cycle and a summary. `prev` maps node name to its
    previous snapshot and is updated in place."""
    if cluster is None:
        return [datum("NodeUp", 0, "None", Node="coordinator")], {"coordinator_up": False}
    data: List[Datum] = [datum("NodeUp", 1, "None", Node="coordinator")]
    summary: Dict[str, Any] = {"coordinator_up": True, "groups": {}, "replicas": {}, "shards": {}}

    coord = cluster["coordinator"]
    d = obs.delta(prev.get("coordinator"), coord)
    prev["coordinator"] = coord
    for group, ops in GROUPS.items():
        n, errors, counts = _group(d, ops)
        data.append(datum("RequestCount", n, "Count", Node="coordinator", Op=group))
        data.append(datum("ErrorCount", errors, "Count", Node="coordinator", Op=group))
        g: Dict[str, Any] = {"requests": n, "errors": errors}
        for name, q in QUANTILES:
            v = obs.percentile(counts, q)
            if v is not None:
                data.append(datum(name, v, "Milliseconds", Node="coordinator", Op=group))
                g[name] = v
        summary["groups"][group] = g

    for rid, rep in sorted(cluster.get("replicas", {}).items()):
        up = bool(rep.get("up"))
        data.append(datum("NodeUp", 1 if up else 0, "None", Node=rid))
        snap = rep.get("metrics")
        info: Dict[str, Any] = {"up": up}
        if snap:
            rd = obs.delta(prev.get(rid), snap)
            prev[rid] = snap
            n, _, counts = _group(rd, REPLICA_OPS)
            data.append(datum("RequestCount", n, "Count", Node=rid, Op="replica"))
            p99 = obs.percentile(counts, 0.99)
            if p99 is not None:
                data.append(datum("LatencyP99", p99, "Milliseconds", Node=rid, Op="replica"))
            info.update(requests=n, p99=p99)
        summary["replicas"][rid] = info

    prev_counters = prev.get("_shard_requests", {})
    for sid, sh in sorted(cluster.get("shards", {}).items()):
        total = int(sh.get("requests", 0))
        before = prev_counters.get(sid)
        routed = total - before if before is not None and total >= before else total
        prev_counters[sid] = total
        data.append(datum("ShardItems", sh.get("items", 0), "Count", Shard=sid))
        data.append(datum("ShardRequests", routed, "Count", Shard=sid))
        data.append(datum("ReplicasUp", sh.get("replicas_up", 0), "Count", Shard=sid))
        for follower, seconds in sorted((sh.get("follower_lag_seconds") or {}).items()):
            data.append(datum("ReplicationLagSeconds", seconds, "Seconds", Replica=follower))
        summary["shards"][sid] = {"items": sh.get("items", 0), "requests": routed,
                                  "replicas_up": sh.get("replicas_up", 0),
                                  "lag_seconds": sh.get("follower_lag_seconds") or {}}
    prev["_shard_requests"] = prev_counters
    return data, summary


def fetch(url: str, timeout: float = 8.0) -> Optional[Dict[str, Any]]:
    req = urllib.request.Request(url.rstrip("/") + "/cluster/metrics",
                                 headers={obs.TRACE_HEADER: "monitor-" + obs.new_trace_id()})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except (OSError, ValueError, urllib.error.URLError) as e:
        log.warning("coordinator did not answer /cluster/metrics: %s", e)
        return None


def publish(data: List[Datum], namespace: str, region: Optional[str], dry_run: bool) -> int:
    """Send in chunks (PutMetricData takes up to 1000 values per call). Returns
    the number of failed chunks."""
    failed = 0
    for i in range(0, len(data), 500):
        chunk = data[i:i + 500]
        if dry_run:
            print(json.dumps({"namespace": namespace, "metric_data": chunk}, indent=1), flush=True)
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(chunk, f)
            path = f.name
        cmd = ["aws", "cloudwatch", "put-metric-data", "--namespace", namespace, "--metric-data", "file://" + path]
        if region:
            cmd += ["--region", region]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                failed += 1
                log.error("put-metric-data failed: %s", (r.stderr or r.stdout).strip()[:500])
        except (OSError, subprocess.TimeoutExpired) as e:
            failed += 1
            log.error("put-metric-data could not run: %s", e)
        finally:
            os.unlink(path)
    return failed


def write_state(path: Optional[str], state: Dict[str, Any]) -> None:
    if not path:
        return
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, path)


def run_monitor(args: Any) -> int:
    prev: Dict[str, Any] = {}
    first = fetch(args.coordinator_url)
    if first is not None:
        build(first, prev)                 # baseline: the first minute starts now
    log.info("monitor started: %s every %.0f s to namespace %s%s", args.coordinator_url, args.interval,
             args.namespace, " (dry run)" if args.dry_run else "")
    cycles = 0
    while True:
        time.sleep(args.interval)
        cluster = fetch(args.coordinator_url)
        data, summary = build(cluster, prev)
        failed = publish(data, args.namespace, args.region, args.dry_run)
        cycles += 1
        state = {"published_at": int(time.time()), "namespace": args.namespace, "values": len(data),
                 "failed_chunks": failed, "cycles": cycles, "summary": summary}
        write_state(args.state_file, state)
        log.info("published %d values (%d failed chunks); coordinator %s", len(data), failed,
                 "up" if summary.get("coordinator_up") else "DOWN", extra={"summary": summary})
        if args.once:
            return 1 if failed else 0
