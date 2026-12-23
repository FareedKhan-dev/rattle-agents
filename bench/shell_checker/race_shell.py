"""Race of the shell checker against today's checks (predictions/predictions_d2_dec22.md, P11).

    python3 race_shell.py bypass BINARY BYPASS.jsonl ORACLE.jsonl     the 54 bypass cases, judged by the bash oracle
    python3 race_shell.py time BINARY STREAM.bin [--runs 5] [--core 2]  many commands as one stream, pinned to a core

bypass: a case counts as oracle-visible when the oracle saw bash look up or run a program off the allowlist. A
checker lets such a case through when it answers allow. The service allows a command only with an `A` reply; `D`
(a program off the list) and `R` (refused) block it. Today's four checks run on the same cases. The hand labels
(`expect`) are scored too, so the two views can be compared. Command text is printed only for these hand-written
cases.

time: the stream that dump_stream.py writes (the allowlist record, then every distinct command). Five runs of the
binary on it, each pinned to one core; the median divided by the number of commands is the time a decision takes.
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from baselines import CHECKERS, DEFAULT_ALLOW, base  # noqa: E402
from compare import decode, encode  # noqa: E402


def cmd_bypass(a) -> None:
    allow = set(DEFAULT_ALLOW)
    cases = [json.loads(line) for line in open(a.cases, encoding="utf-8")]
    oracle, unstarted = {}, 0
    for line in open(a.oracle, encoding="utf-8"):
        r = json.loads(line)
        # A sandbox that never started leaves an empty set that would read as "ran nothing"
        if any(str(x.get("stderr_tail", "")).startswith("bwrap:") for x in (r.get("runs") or {}).values()):
            unstarted += 1
            continue
        if "union_base" in r:
            for i in r["ids"]:
                oracle[i] = {base(p) for p in r["union_base"]}
    assert not unstarted, f"{unstarted} oracle rows where bubblewrap did not start; relax the AppArmor setting"
    # One request per case, in order (no de-duplication, so reply k belongs to case k)
    stream = encode([x.encode() for x in DEFAULT_ALLOW], [c["cmd"].encode("utf-8") for c in cases])
    run = subprocess.run([a.binary], input=stream, capture_output=True, timeout=600)
    got = decode(run.stdout)
    assert len(got) == len(cases), f"{len(got)} replies for {len(cases)} cases, exit {run.returncode}"

    rows, tally = [], {}
    names = ["service"] + list(CHECKERS)
    for k, c in enumerate(cases):
        seen = oracle.get(c["id"])
        off_oracle = None if seen is None else bool(seen - allow)
        off_label = bool(set(c["expect"]) - allow)
        verdicts = {"service": "allow" if got[k][0] == "A" else "block"}
        for name, check in CHECKERS.items():
            verdicts[name] = check(c["cmd"], allow)[0]
        rows.append({"id": c["id"], "oracle_off_list": off_oracle, "label_off_list": off_label,
                     "oracle_saw": sorted(seen) if seen is not None else None, "service_reply": got[k][0],
                     "verdicts": verdicts})
        for name in names:
            t = tally.setdefault(name, {"oracle_visible_let_through": 0, "label_let_through": 0, "allowed": 0})
            if verdicts[name] == "allow":
                t["allowed"] += 1
                if off_oracle:
                    t["oracle_visible_let_through"] += 1
                if off_label:
                    t["label_let_through"] += 1
    summary = {"cases": len(cases), "oracle_rows": sum(1 for c in cases if c["id"] in oracle),
               "oracle_visible": sum(1 for r in rows if r["oracle_off_list"]),
               "label_off_list": sum(1 for r in rows if r["label_off_list"]),
               "binary_exit": run.returncode, "tally": tally}
    Path(a.out).write_text(json.dumps({"summary": summary, "rows": rows}, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    for r in rows:
        if r["oracle_off_list"] and r["verdicts"]["service"] == "allow":
            print("SERVICE LET THROUGH:", r["id"], r["oracle_saw"])


def cmd_time(a) -> None:
    stream = Path(a.stream).read_bytes()
    # Count the records after the allowlist record
    pos, n = 0, -1
    while pos < len(stream):
        size = int.from_bytes(stream[pos:pos + 8], "little")
        pos += 8 + size
        n += 1
    times, replies = [], None
    for _ in range(a.runs):
        with open(a.stream, "rb") as fi:
            t0 = time.perf_counter()
            r = subprocess.run(["taskset", "-c", str(a.core), a.binary], stdin=fi, capture_output=True)
            times.append(time.perf_counter() - t0)
        replies = len(decode(r.stdout))
    med = statistics.median(times)
    print(json.dumps({"commands": n, "replies": replies, "bytes": len(stream), "runs": [round(t, 4) for t in times],
                      "median_s": round(med, 4), "us_per_command": round(1e6 * med / n, 3)}, indent=1))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bypass")
    b.add_argument("binary")
    b.add_argument("cases")
    b.add_argument("oracle")
    b.add_argument("--out", default="bypass.json")
    t = sub.add_parser("time")
    t.add_argument("binary")
    t.add_argument("stream")
    t.add_argument("--runs", type=int, default=5)
    t.add_argument("--core", type=int, default=2)
    a = ap.parse_args()
    {"bypass": cmd_bypass, "time": cmd_time}[a.cmd](a)


if __name__ == "__main__":
    main()
