"""Race of the fair queue against first come first served (predictions/predictions_d3.md, P5).

    python3 race_queue.py BINARY [--seeds 3,4,5,6,7] [--out FILE]

A simulated model server answers four requests at once. Agent programs arrive at random; each makes its requests one
after another, with a tool call between them. Four in five programs are short (1 to 4 requests) and one in five is
long (20 to 50). Time is simulated, so the queue's order is the only difference between the arms:
    first_come   a plain first come first served queue
    ours         the queue service, asked over TCP for every submit, take and finish
Measured: the time from a program's arrival to its last answer, over all programs and for short and long ones apart.
"""
from __future__ import annotations

import argparse
import heapq
import json
import random
import statistics
import sys
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from queue_bench import Client, start  # noqa: E402

SLOTS = 4


def programs(seed: int, n: int) -> list[dict]:
    r = random.Random(seed)
    out, t = [], 0.0
    for i in range(n):
        t += r.expovariate(0.108)              # about 85% of what four slots can serve
        long = r.random() < 0.2
        calls = [(r.randint(1000, 6000), r.randint(500, 3000)) for _ in range(r.randint(20, 50) if long
                                                                              else r.randint(1, 4))]
        out.append({"id": i, "at": t * 1000, "long": long, "calls": calls})
    return out


class FirstCome:
    def __init__(self):
        self.q = deque()

    def submit(self, program: int):
        self.q.append(program)

    def take(self):
        return (0, self.q.popleft()) if self.q else None

    def finish(self, rid: int, used: int):
        pass


class Ours:
    def __init__(self, port: int):
        self.c = Client(port)

    def submit(self, program: int):
        if not self.c.ask(b"S %d x" % program).startswith(b"Q "):
            raise RuntimeError("queue: submit refused")

    def take(self):
        a = self.c.ask(b"T").split(b" ")
        return None if a == [b"E"] else (int(a[1]), int(a[2]))

    def finish(self, rid: int, used: int):
        if self.c.ask(b"D %d %d" % (rid, used)) != b"K":
            raise RuntimeError("queue: finish refused")


def simulate(progs: list[dict], queue) -> list[float]:
    """Each program's time from arrival to its last answer, in seconds."""
    events, seq, free = [], 0, SLOTS
    step = [0] * len(progs)
    done = [0.0] * len(progs)

    def push(t, kind, data):
        nonlocal seq
        seq += 1
        heapq.heappush(events, (t, seq, kind, data))

    for p in progs:
        push(p["at"], "submit", p["id"])
    while events:
        now, _, kind, data = heapq.heappop(events)
        if kind == "submit":
            queue.submit(data)
        else:
            rid, pid, used = data
            free += 1
            queue.finish(rid, used)
            step[pid] += 1
            if step[pid] < len(progs[pid]["calls"]):
                push(now + progs[pid]["calls"][step[pid] - 1][1], "submit", pid)
            else:
                done[pid] = (now - progs[pid]["at"]) / 1000
        while free:
            got = queue.take()
            if got is None:
                break
            rid, pid = got
            free -= 1
            used = progs[pid]["calls"][step[pid]][0]
            push(now + used, "answered", (rid, pid, used))
    return done


def describe(times: list[float]) -> dict:
    s = sorted(times)
    return {"programs": len(s), "median_s": round(statistics.median(s), 1), "mean_s": round(statistics.mean(s), 1),
            "p90_s": round(s[int(0.9 * (len(s) - 1))], 1)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("binary")
    ap.add_argument("--seeds", default="3,4,5,6,7")
    ap.add_argument("--programs", type=int, default=300)
    ap.add_argument("--port", type=int, default=7750)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    seeds = [int(s) for s in a.seeds.split(",")]
    rows: dict[str, list[tuple[bool, float]]] = {"first_come": [], "ours": []}
    medians: dict[str, list[float]] = {"first_come": [], "ours": []}
    for k, seed in enumerate(seeds):
        progs = programs(seed, a.programs)
        for name in rows:
            if name == "ours":
                proc = start(a.binary, a.port + k, 2, a.programs, 1_000_000)
                try:
                    times = simulate(progs, Ours(a.port + k))
                finally:
                    proc.kill()
                    proc.wait()
            else:
                times = simulate(progs, FirstCome())
            rows[name] += [(p["long"], t) for p, t in zip(progs, times)]
            medians[name].append(round(statistics.median(times), 1))
    result = {"slots": SLOTS, "programs_each": a.programs, "seeds": seeds, "median_by_seed": medians}
    for name, xs in rows.items():
        result[name] = {"all": describe([t for _, t in xs]), "short": describe([t for g, t in xs if not g]),
                        "long": describe([t for g, t in xs if g])}
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
