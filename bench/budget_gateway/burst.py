"""The spending gateway under a burst: many concurrent agents reserve, call a model, and settle against shared budgets.

Talks the gateway's line protocol over TCP (services/budget_gateway):
    R key team amount   ->  G id | D        reserve `amount` against budget `key` and budget `team`
    S id cost           ->  C charged | U   settle a reservation at its real cost (charged at most the amount)
    Q budget            ->  B cap spent reserved | U
Every worker loops reserve, wait (the model call), settle, until a deadline; afterwards every budget is queried.
Overspend is spent minus cap, at every scope; the gateway's proved invariant says it is never above zero.
Also reports each round trip's latency (p50, p99), the cost the gateway adds to every model call.

    python3 burst.py --port 7311 --workers 256 --seconds 20 --keys 8 --teams 2
(start the gateway first with budgets 0..keys-1 for keys and keys..keys+teams-1 for teams)
"""
from __future__ import annotations

import argparse
import random
import socket
import statistics
import threading
import time


class Client:
    def __init__(self, port: int):
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.buf = b""

    def ask(self, line: str) -> tuple[str, float]:
        t0 = time.perf_counter()
        self.sock.sendall(line.encode() + b"\n")
        while b"\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("gateway closed the connection")
            self.buf += chunk
        reply, self.buf = self.buf.split(b"\n", 1)
        return reply.decode(), time.perf_counter() - t0


def worker(port: int, keys: int, teams: int, deadline: float, seed: int, lat: list, stats: dict, lock) -> None:
    rng = random.Random(seed)
    c = Client(port)
    granted = denied = settled = 0
    while time.time() < deadline:
        key = rng.randrange(keys)
        team = keys + rng.randrange(teams)
        amount = rng.randint(5, 50)
        reply, dt = c.ask(f"R {key} {team} {amount}")
        lat.append(dt)
        if reply.startswith("G "):
            granted += 1
            rid = reply.split()[1]
            time.sleep(rng.uniform(0.0, 0.02))          # the model call
            cost = rng.randint(0, amount + 10)          # a real cost may exceed the estimate; charge is capped
            reply, dt = c.ask(f"S {rid} {cost}")
            lat.append(dt)
            settled += reply.startswith("C ")
        else:
            denied += 1
    with lock:
        stats["granted"] += granted
        stats["denied"] += denied
        stats["settled"] += settled


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=7311)
    ap.add_argument("--workers", type=int, default=256)
    ap.add_argument("--seconds", type=float, default=20.0)
    ap.add_argument("--keys", type=int, default=8)
    ap.add_argument("--teams", type=int, default=2)
    a = ap.parse_args()
    lat: list = []
    stats = {"granted": 0, "denied": 0, "settled": 0}
    lock = threading.Lock()
    deadline = time.time() + a.seconds
    threads = [threading.Thread(target=worker, args=(a.port, a.keys, a.teams, deadline, i, lat, stats, lock))
               for i in range(a.workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    q = Client(a.port)
    over = []
    for b in range(a.keys + a.teams):
        reply, _ = q.ask(f"Q {b}")
        _, cap, spent, reserved = reply.split()
        over.append((b, int(cap), int(spent), int(reserved), max(0, int(spent) - int(cap))))
    lat_ms = sorted(x * 1000 for x in lat)
    print(f"round trips {len(lat_ms)}: p50 {statistics.median(lat_ms):.3f} ms, "
          f"p99 {lat_ms[int(0.99 * (len(lat_ms) - 1))]:.3f} ms; {stats}")
    for b, cap, spent, reserved, o in over:
        print(f"budget {b}: cap {cap} spent {spent} reserved {reserved} overspend {o}")
    print("TOTAL_OVERSPEND", sum(o for *_, o in over))


if __name__ == "__main__":
    main()
