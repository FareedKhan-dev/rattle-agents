"""Race of the cache-aware router on simulated model servers (predictions/predictions_d3.md, P4).

    python3 race_router.py BINARY [--seeds 3,4,5] [--out FILE]

Four simulated copies of a model server, each with its own prefix cache of blocks (16 tokens a block, least recently
used blocks leave first, a prompt's tail before its start, as serving engines do it). Conversations arrive at random;
each starts with one of six shared system prompts and grows on every turn. A copy reads one prompt at a time, only the
blocks it does not hold yet, then writes its answer. Time is simulated. Every arm sees the same conversations:
    round_robin   the next copy in turn
    least_loaded  the copy with the fewest requests in flight
    sticky        the copy given by the conversation's number (session affinity)
    ours          the router service, asked over TCP for every request and told when each one finishes
Measured: the share of prompt blocks already on the chosen copy, the busiest copy's share of the requests (1.0 is
even), and the simulated wait until an answer starts. Run with small caches and again with caches four times as large.
"""
from __future__ import annotations

import argparse
import heapq
import json
import random
import statistics
import sys
from collections import OrderedDict, deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from router_bench import Client, start  # noqa: E402

COPIES = 4
READ_S = 0.004        # seconds to read one new block (4,000 tokens a second)
WRITE_S = 0.4         # seconds to write one block (40 tokens a second)
SLACK = 2


def workload(seed: int, conversations: int) -> list[dict]:
    r = random.Random(seed)
    fresh = iter(lambda: r.getrandbits(62) + 1, None)
    systems = [[next(fresh) for _ in range(64)] for _ in range(6)]
    out, t = [], 0.0
    for c in range(conversations):
        t += r.expovariate(0.3)
        turns = [{"new": [next(fresh) for _ in range(r.randint(8, 80))],
                  "answer": [next(fresh) for _ in range(r.randint(4, 30))],
                  "pause": r.uniform(1.0, 8.0)} for _ in range(r.randint(4, 20))]
        out.append({"id": c, "at": t, "system": systems[r.randrange(len(systems))], "turns": turns})
    return out


class Cache:
    """One copy's prefix cache."""

    def __init__(self, blocks: int):
        self.size, self.held = blocks, OrderedDict()

    def leading(self, prompt: list[int]) -> int:
        n = 0
        for b in prompt:
            if b not in self.held:
                break
            n += 1
        return n

    def keep(self, blocks: list[int]) -> None:
        for b in reversed(blocks):              # the start of a prompt is touched last, so it stays longest
            self.held[b] = None
            self.held.move_to_end(b)
        while len(self.held) > self.size:
            self.held.popitem(last=False)


class RoundRobin:
    def __init__(self):
        self.n = -1

    def route(self, conv, prompt, load):
        self.n += 1
        return self.n % COPIES

    def done(self, copy):
        pass


class LeastLoaded(RoundRobin):
    def route(self, conv, prompt, load):
        return load.index(min(load))


class Sticky(RoundRobin):
    def route(self, conv, prompt, load):
        return conv % COPIES


class Ours(RoundRobin):
    def __init__(self, port: int):
        self.c = Client(port)

    def route(self, conv, prompt, load):
        a = self.c.ask(b"R " + b" ".join(b"%d" % b for b in prompt)).split()
        if len(a) != 3 or a[0] != b"A":
            raise RuntimeError(f"router: {a!r}")
        return int(a[1])

    def done(self, copy):
        if self.c.ask(b"D %d" % copy) != b"K":
            raise RuntimeError("router: finish refused")


def simulate(convs: list[dict], policy, blocks: int) -> dict:
    caches = [Cache(blocks) for _ in range(COPIES)]
    waiting = [deque() for _ in range(COPIES)]
    reading = [False] * COPIES
    load, served = [0] * COPIES, [0] * COPIES
    history = {c["id"]: list(c["system"]) for c in convs}
    events, seq = [], 0
    found = asked = 0
    waits: list[float] = []

    def push(t, kind, data):
        nonlocal seq
        seq += 1
        heapq.heappush(events, (t, seq, kind, data))

    def begin(copy, now):
        nonlocal found, asked
        if reading[copy] or not waiting[copy]:
            return
        conv, k, prompt, asked_at = waiting[copy].popleft()
        reading[copy] = True
        n = caches[copy].leading(prompt)
        found += n
        asked += len(prompt)
        push(now + (len(prompt) - n) * READ_S, "read", (copy, conv, k, prompt, asked_at))

    for c in convs:
        push(c["at"], "ask", (c, 0))
    while events:
        now, _, kind, data = heapq.heappop(events)
        if kind == "ask":
            conv, k = data
            history[conv["id"]] += conv["turns"][k]["new"]
            prompt = list(history[conv["id"]])
            copy = policy.route(conv["id"], prompt, load)
            load[copy] += 1
            served[copy] += 1
            waiting[copy].append((conv, k, prompt, now))
            begin(copy, now)
        elif kind == "read":
            copy, conv, k, prompt, asked_at = data
            waits.append(now - asked_at)
            caches[copy].keep(prompt)
            reading[copy] = False
            push(now + len(conv["turns"][k]["answer"]) * WRITE_S, "answered", (copy, conv, k, prompt))
            begin(copy, now)
        else:
            copy, conv, k, prompt = data
            answer = conv["turns"][k]["answer"]
            history[conv["id"]] += answer
            caches[copy].keep(prompt + answer)
            load[copy] -= 1
            policy.done(copy)
            if k + 1 < len(conv["turns"]):
                push(now + conv["turns"][k]["pause"], "ask", (conv, k + 1))
    waits.sort()
    return {"requests": sum(served), "blocks_found": found, "blocks_asked": asked, "found_share": found / asked,
            "busiest_over_even": max(served) * COPIES / sum(served), "wait_mean_s": statistics.mean(waits),
            "wait_p95_s": waits[int(0.95 * (len(waits) - 1))]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("binary")
    ap.add_argument("--seeds", default="3,4,5")
    ap.add_argument("--conversations", type=int, default=400)
    ap.add_argument("--caches", default="6000,24000")
    ap.add_argument("--port", type=int, default=7650)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    seeds = [int(s) for s in a.seeds.split(",")]
    result = {"copies": COPIES, "conversations_each": a.conversations, "seeds": seeds, "slack": SLACK,
              "read_seconds_a_block": READ_S, "write_seconds_a_block": WRITE_S, "by_cache": {}}
    port = a.port
    for blocks in [int(b) for b in a.caches.split(",")]:
        rows: dict[str, list[dict]] = {}
        for seed in seeds:
            convs = workload(seed, a.conversations)
            for name in ("round_robin", "least_loaded", "sticky", "ours"):
                if name == "ours":
                    port += 1
                    proc = start(a.binary, port, 2, COPIES, 2_000_000, SLACK)
                    try:
                        row = simulate(convs, Ours(port), blocks)
                    finally:
                        proc.kill()
                        proc.wait()
                else:
                    policy = {"round_robin": RoundRobin, "least_loaded": LeastLoaded, "sticky": Sticky}[name]()
                    row = simulate(convs, policy, blocks)
                rows.setdefault(name, []).append(row)
        result["by_cache"][blocks] = {
            name: {"requests": sum(x["requests"] for x in rs),
                   "found_share": round(sum(x["blocks_found"] for x in rs) / sum(x["blocks_asked"] for x in rs), 4),
                   "found_share_by_seed": [round(x["found_share"], 4) for x in rs],
                   "busiest_over_even": round(max(x["busiest_over_even"] for x in rs), 3),
                   "wait_mean_s": round(statistics.mean(x["wait_mean_s"] for x in rs), 3),
                   "wait_p95_s": round(statistics.mean(x["wait_p95_s"] for x in rs), 3)}
            for name, rs in rows.items()}
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
