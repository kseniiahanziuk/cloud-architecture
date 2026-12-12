#!/usr/bin/env python3
"""Compare YCSB runs: the M2 baseline against one or more M3 runs.

  python3 capstone-m3/bench/compare.py \\
      capstone-m2/bench/raw/20261209T222758Z-workloada-r100000-o200000-t8 \\
      capstone-m3/bench/raw/<run 1> [capstone-m3/bench/raw/<run 2> ...]

Each argument is a run directory written by run_ycsb.sh (it reads load.txt and
run.txt; summary.txt is enough if those are missing). Prints a Markdown table
with throughput and average / p95 / p99 latency in milliseconds per phase and
operation, and the change of every M3 value against the first (baseline)
column. When there are several M3 runs, a "median" column is added. Standard
library only, so it runs in CloudShell.
"""
from __future__ import annotations

import os
import re
import statistics
import sys
from typing import Dict, List, Optional, Tuple

LINE = re.compile(r"^\[(\w+)\], ([^,]+), ([0-9.]+)$")
METRICS = [("Throughput(ops/sec)", "ops/s", 1.0), ("AverageLatency(us)", "avg ms", 1000.0),
           ("95thPercentileLatency(us)", "p95 ms", 1000.0), ("99thPercentileLatency(us)", "p99 ms", 1000.0)]


def parse(lines: List[str]) -> Dict[Tuple[str, str], float]:
    out: Dict[Tuple[str, str], float] = {}
    for line in lines:
        m = LINE.match(line.strip())
        if m:
            out[(m.group(1), m.group(2))] = float(m.group(3))
    return out


def load_run(path: str) -> Dict[str, Dict[Tuple[str, str], float]]:
    """{"load": {...}, "run": {...}}: from load.txt / run.txt, or from the two
    halves of summary.txt (each half starts with an [OVERALL], RunTime line)."""
    phases: Dict[str, Dict[Tuple[str, str], float]] = {}
    for phase in ("load", "run"):
        f = os.path.join(path, f"{phase}.txt")
        if os.path.exists(f):
            with open(f, encoding="utf-8", errors="replace") as fh:
                phases[phase] = parse(fh.readlines())
    if len(phases) == 2:
        return phases
    with open(os.path.join(path, "summary.txt"), encoding="utf-8") as fh:
        lines = fh.readlines()
    starts = [i for i, l in enumerate(lines) if l.startswith("[OVERALL], RunTime")]
    if len(starts) < 2:
        sys.exit(f"{path}: expected load and run sections in summary.txt")
    return {"load": parse(lines[starts[0]:starts[1]]), "run": parse(lines[starts[1]:])}


def fmt(v: Optional[float], unit: str) -> str:
    if v is None:
        return "-"
    return f"{v:,.0f}".replace(",", " ") if unit == "ops/s" else f"{v:.2f}"


def main(argv: List[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    runs = [load_run(p) for p in argv]
    names = ["M2 baseline"] + [f"M3 #{i}" for i in range(1, len(runs))]
    median = len(runs) > 2
    header = ["phase", "operation", "metric"] + names + (["M3 median"] if median else []) + ["change"]
    print("| " + " | ".join(header) + " |")
    print("|" + "---|" * len(header))
    rows = [("load", "OVERALL"), ("load", "INSERT"), ("run", "OVERALL"), ("run", "READ"), ("run", "UPDATE")]
    for phase, op in rows:
        for key, label, div in METRICS:
            if (op == "OVERALL") != (key.startswith("Throughput")):
                continue
            vals = [r[phase].get((op, key)) for r in runs]
            vals = [None if v is None else v / div for v in vals]
            m3 = [v for v in vals[1:] if v is not None]
            ref = statistics.median(m3) if m3 else None
            change = "-" if ref is None or not vals[0] else f"{(ref - vals[0]) / vals[0] * 100:+.0f} %"
            cells = [phase, op, label] + [fmt(v, label) for v in vals]
            if median:
                cells.append(fmt(ref, label))
            cells.append(change)
            print("| " + " | ".join(cells) + " |")
    print()
    for name, r in zip(names, runs):
        bad = {k: v for k, v in {**r["load"], **r["run"]}.items() if k[1].startswith("Return=") and k[1] != "Return=OK"}
        print(f"- {name}: non-OK returns: {', '.join(f'{k[0]} {k[1]} {int(v)}' for k, v in bad.items()) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
