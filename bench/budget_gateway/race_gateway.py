"""Race of the spending gateway against checking first and adding later (predictions/predictions_d3.md, P6).

    python3 race_gateway.py race BINARY [--rounds 10] [--out FILE]
    python3 race_gateway.py check-then-add PORT CAP0 CAP1 ...        (the other arm's server, started by `race`)

Both servers speak the gateway's line protocol and hold the same eleven budgets: 0 the whole gateway, 1 to 8 keys, 9
and 10 teams. `check-then-add` is the usual way: a call may start when what is spent plus its estimate fits the cap,
and its real cost is added when it ends, so a call in flight is not counted.

A round starts a fresh server and lets 200 agents, each on its own connection, make 40 calls each: ask for the
estimate, wait 5 to 35 ms (the model), report the real cost (60% to 100% of the estimate). Together they ask for about
three times the whole cap, so most calls meet a cap that is nearly full. At the end every budget is read back.
Measured: money spent over each cap, and the time each question to the server takes.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import random
import socket
import socketserver
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

CAPS = [60_000] + [10_000] * 8 + [35_000] * 2
PROCESSES, THREADS, CALLS = 8, 25, 40


# ---- the usual way: check, then add ----

class Books:
    def __init__(self, caps: list[int]):
        self.caps, self.spent = caps, [0] * len(caps)
        self.calls: list[tuple[int, int] | None] = []
        self.lock = threading.Lock()

    def answer(self, line: bytes) -> bytes:
        w = line.split()
        with self.lock:
            if len(w) == 4 and w[0] == b"R":
                key, team, amount = int(w[1]), int(w[2]), int(w[3])
                if any(self.spent[b] + amount > self.caps[b] for b in (0, key, team)):
                    return b"D"
                self.calls.append((key, team))
                return b"G %d" % (len(self.calls) - 1)
            if len(w) == 3 and w[0] == b"S":
                i, cost = int(w[1]), int(w[2])
                if i >= len(self.calls) or self.calls[i] is None:
                    return b"U"
                key, team = self.calls[i]
                self.calls[i] = None
                for b in (0, key, team):
                    self.spent[b] += cost
                return b"C %d" % cost
            if len(w) == 2 and w[0] == b"Q":
                return b"B %d %d 0" % (self.caps[int(w[1])], self.spent[int(w[1])])
        return b"?"


def serve_check_then_add(port: int, caps: list[int]) -> None:
    books = Books(caps)

    class Handler(socketserver.StreamRequestHandler):
        disable_nagle_algorithm = True

        def handle(self):
            for line in self.rfile:
                self.wfile.write(books.answer(line) + b"\n")

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = True
        request_queue_size = 512

    Server(("127.0.0.1", port), Handler).serve_forever()


# ---- the agents ----

class Client:
    def __init__(self, port: int):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=60)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.file = self.sock.makefile("rb")

    def ask(self, line: bytes) -> tuple[bytes, float]:
        t0 = time.perf_counter()
        self.sock.sendall(line + b"\n")
        reply = self.file.readline().rstrip(b"\n")
        return reply, time.perf_counter() - t0


def agents(args) -> tuple[int, int, list[float]]:
    port, seed, go = args
    totals, lat, lock = [0, 0], [], threading.Lock()

    def one(k: int) -> None:
        r = random.Random(seed * 1000 + k)
        c = Client(port)
        mine, granted, refused = [], 0, 0
        while time.time() < go:                      # everyone starts at the same moment
            time.sleep(0.001)
        for _ in range(CALLS):
            amount = r.randint(5, 50)
            reply, dt = c.ask(b"R %d %d %d" % (r.randint(1, 8), r.randint(9, 10), amount))
            mine.append(dt)
            if reply.startswith(b"G "):
                granted += 1
                time.sleep(r.uniform(0.005, 0.035))
                reply, dt = c.ask(b"S %s %d" % (reply[2:], max(1, round(amount * r.uniform(0.6, 1.0)))))
                mine.append(dt)
                if not reply.startswith(b"C "):
                    raise RuntimeError(f"settle: {reply!r}")
            else:
                refused += 1
        with lock:
            totals[0] += granted
            totals[1] += refused
            lat.extend(mine)

    threads = [threading.Thread(target=one, args=(k,)) for k in range(THREADS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return totals[0], totals[1], lat


def wait_port(port: int) -> None:
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"nothing listens on {port}")


def one_round(arm: str, binary: str, port: int, seed: int) -> dict:
    caps = [str(c) for c in CAPS]
    if arm == "ours":
        proc = subprocess.Popen([binary, str(port), "210"] + caps)
    else:
        proc = subprocess.Popen([sys.executable, __file__, "check-then-add", str(port)] + caps)
    try:
        wait_port(port)
        go = time.time() + 1.0
        with mp.get_context("fork").Pool(PROCESSES) as pool:
            got = pool.map(agents, [(port, seed * 100 + p, go) for p in range(PROCESSES)], chunksize=1)
        c = Client(port)
        budgets = [[int(x) for x in c.ask(b"Q %d" % b)[0].split()[1:]] for b in range(len(CAPS))]
    finally:
        proc.kill()
        proc.wait()
    lat = [x for g in got for x in g[2]]
    return {"granted": sum(g[0] for g in got), "refused": sum(g[1] for g in got),
            "over": [max(0, spent - cap) for cap, spent, _ in budgets], "spent_whole": budgets[0][1],
            "still_reserved": sum(b[2] for b in budgets), "lat": lat}


def race(binary: str, rounds: int, port: int) -> dict:
    result: dict = {"caps": CAPS, "agents": PROCESSES * THREADS, "calls_each": CALLS, "rounds": rounds}
    for arm in ("ours", "check_then_add"):
        rows = [one_round(arm, binary, port + 20 * (arm != "ours") + i, 3 + i) for i in range(rounds)]
        lat = sorted(x * 1000 for r in rows for x in r["lat"])
        result[arm] = {
            "granted": sum(r["granted"] for r in rows), "refused": sum(r["refused"] for r in rows),
            "rounds_with_any_budget_over": sum(any(r["over"]) for r in rows),
            "whole_cap_over_by_round": [r["over"][0] for r in rows],
            "whole_cap_over_max_share": round(max(r["over"][0] for r in rows) / CAPS[0], 4),
            "whole_cap_over_mean_share": round(statistics.mean(r["over"][0] for r in rows) / CAPS[0], 4),
            "budgets_over_all_rounds": sum(o > 0 for r in rows for o in r["over"]),
            "money_over_all_budgets": sum(o for r in rows for o in r["over"]),
            "spent_whole_mean_share": round(statistics.mean(r["spent_whole"] for r in rows) / CAPS[0], 4),
            "still_reserved_at_end": sum(r["still_reserved"] for r in rows),
            "questions": len(lat), "question_p50_ms": round(statistics.median(lat), 3),
            "question_p99_ms": round(lat[int(0.99 * (len(lat) - 1))], 3)}
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("race")
    r.add_argument("binary")
    r.add_argument("--rounds", type=int, default=10)
    r.add_argument("--port", type=int, default=7320)
    r.add_argument("--out", default="")
    s = sub.add_parser("check-then-add")
    s.add_argument("port", type=int)
    s.add_argument("caps", type=int, nargs="+")
    a = ap.parse_args()
    if a.cmd == "check-then-add":
        serve_check_then_add(a.port, a.caps)
        return
    result = race(a.binary, a.rounds, a.port)
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
