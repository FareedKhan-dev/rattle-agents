"""Race of the dependency-ordered dispatcher (predictions/predictions_d3.md, P9).

    python3 race_dispatch.py BINARY [--seed 3] [--batches 100] [--out FILE]

Fake tool servers answer each call after a set delay (20 to 200 ms) and log when it arrived and when it was answered.
A batch is one agent step of 2 to 10 calls, some of which need another call's answer first. Every arm runs the same
batches against the same servers:
    one_by_one    each call after the one before it has answered, in an order that respects what each call needs
    all_at_once   every call started at once, as harnesses run the calls of one step
    ours          the dispatcher service
Measured: the time a batch takes, and the calls that reached their tool before something they need had answered. The
shortest possible time (the longest chain of delays) is given beside them.
"""
from __future__ import annotations

import argparse
import json
import random
import socket
import statistics
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dispatch_bench as D  # noqa: E402


def batch(r: random.Random, b: int, ports: list[int]) -> list[dict]:
    calls = []
    for i in range(r.randint(2, 10)):
        cid = f"b{b}c{i}"
        call = {"id": cid, "port": r.choice(ports), "line": f"ok {cid} {r.choice([20, 50, 100, 200])}"}
        needs = [f"b{b}c{j}" for j in range(i) if r.random() < 0.2]
        if needs:
            call["after"] = needs
        calls.append(call)
    return calls


def tool(call: dict) -> str:
    with socket.create_connection(("127.0.0.1", call["port"])) as s:
        s.sendall(call["line"].encode() + b"\n")
        return s.makefile("rb").readline().decode().rstrip("\n")


def one_by_one(calls: list[dict]) -> list[str]:
    return [tool(c) for c in calls]                  # a call only ever needs earlier ones


def all_at_once(calls: list[dict]) -> list[str]:
    out = [""] * len(calls)

    def run(i):
        out[i] = tool(calls[i])

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(calls))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return out


def shortest(calls: list[dict]) -> float:
    end: dict[str, int] = {}
    for c in calls:
        end[c["id"]] = max((end[d] for d in c.get("after", [])), default=0) + int(c["line"].split()[2])
    return max(end.values()) / 1000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("binary")
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--batches", type=int, default=100)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    ports = D.start_tools(8300)
    proc = D.start(a.binary, 8309, 2, 10)
    r = random.Random(a.seed)
    batches = [batch(r, b, ports) for b in range(a.batches)]
    with_needs = [any("after" in c for c in calls) for calls in batches]
    result = {"seed": a.seed, "batches": a.batches, "calls": sum(len(x) for x in batches),
              "calls_that_need_another": sum("after" in c for x in batches for c in x),
              "batches_with_a_need": sum(with_needs), "delays_total_s": round(sum(
                  int(c["line"].split()[2]) for x in batches for c in x) / 1000, 2),
              "shortest_possible_s": round(sum(shortest(x) for x in batches), 2)}
    try:
        client = D.Client(8309)

        def ours(calls):
            reply = json.loads(client.ask("B " + json.dumps(calls)))
            return [x.get("reply", "error") for x in reply["results"]]

        for name, arm in (("one_by_one", one_by_one), ("all_at_once", all_at_once), ("ours", ours)):
            times, early, early_batches, wrong = [], 0, 0, 0
            for calls in batches:
                with D.LOG_LOCK:
                    D.LOG.clear()
                t0 = time.monotonic()
                replies = arm(calls)
                times.append(time.monotonic() - t0)
                wrong += replies != [f"done {c['id']} {c['line']}" for c in calls]
                with D.LOG_LOCK:
                    log = {cid: (arrived, answered) for cid, arrived, answered in D.LOG}
                bad = sum(any(log[c["id"]][0] < log[d][1] for d in c.get("after", [])) for c in calls)
                early += bad
                early_batches += bad > 0
            result[name] = {"total_s": round(sum(times), 2), "median_batch_ms": round(statistics.median(times) * 1000),
                            "calls_started_too_early": early, "batches_with_one": early_batches,
                            "batches_with_a_wrong_reply": wrong}
        client.close()
    finally:
        proc.kill()
        proc.wait()
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
