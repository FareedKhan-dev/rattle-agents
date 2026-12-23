"""One Rattle build against several rustc builds of the same source, on one request stream.

    python3 compare_with_rustc.py NAME INPUT --out OUT.json [--tables FILE] [--runs 9] [--core 2] LABEL=BINARY ...

The first LABEL=BINARY is Rattle's. Every binary reads INPUT on stdin (and FILE on descriptor 3 when given), pinned to
one core. The builds take turns (one run of each per round, in an order that rotates), so a slow moment of the machine
falls on all of them. The outputs must be byte for byte the same, or the run stops. Input and outputs belong in memory
(/dev/shm), so no disk is timed. Prints a row a build and writes the numbers, with every run, to OUT.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import subprocess
import time
from pathlib import Path


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 22):
            h.update(block)
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("input")
    ap.add_argument("--out", required=True)
    ap.add_argument("--tables", default="")
    ap.add_argument("--runs", type=int, default=9)
    ap.add_argument("--core", type=int, default=2)
    ap.add_argument("builds", nargs="+")
    a = ap.parse_args()
    builds = [b.split("=", 1) for b in a.builds]
    size = Path(a.input).stat().st_size
    times: dict[str, list[float]] = {label: [] for label, _ in builds}
    digests: dict[str, str] = {}
    for r in range(a.runs):
        order = builds[r % len(builds):] + builds[:r % len(builds)]
        for label, binary in order:
            out = Path(a.input).with_name(f"{a.name}.{label}.out")
            cmd = ["taskset", "-c", str(a.core), binary]
            if a.tables:
                cmd = ["taskset", "-c", str(a.core), "bash", "-c", 'exec "$0" 3< "$1"', binary, a.tables]
            with open(a.input, "rb") as fi, open(out, "wb") as fo:
                t0 = time.perf_counter()
                code = subprocess.run(cmd, stdin=fi, stdout=fo).returncode
                times[label].append(time.perf_counter() - t0)
            if code != 0:
                raise SystemExit(f"{a.name}: {label} exited {code}")
            if r == 0:
                digests[label] = digest(out)
            out.unlink()
    if len(set(digests.values())) != 1:
        raise SystemExit(f"{a.name}: the outputs differ: {digests}")
    first = statistics.median(times[builds[0][0]])
    rows = {}
    for label, _ in builds:
        med = statistics.median(times[label])
        rows[label] = {"median_s": round(med, 5), "min_s": round(min(times[label]), 5),
                       "max_s": round(max(times[label]), 5), "mb_per_s": round(size / 1e6 / med, 1),
                       "over_rattle": round(med / first, 4), "runs_s": [round(t, 5) for t in times[label]]}
    fastest = min((l for l, _ in builds[1:]), key=lambda l: rows[l]["median_s"])
    result = {"name": a.name, "input_mb": round(size / 1e6, 2), "runs": a.runs, "core": a.core,
              "outputs_identical": True, "output_sha256": digests[builds[0][0]], "builds": rows,
              "fastest_rustc": fastest, "fastest_rustc_over_rattle": rows[fastest]["over_rattle"]}
    Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"{a.name}: {result['input_mb']} MB, {a.runs} runs each, outputs identical")
    for label, _ in builds:
        w = rows[label]
        print(f"  {label:10} {w['median_s']:.4f} s ({w['min_s']:.4f} to {w['max_s']:.4f}), {w['mb_per_s']} MB/s, "
              f"{w['over_rattle']:.2f} of Rattle's time")


if __name__ == "__main__":
    main()
