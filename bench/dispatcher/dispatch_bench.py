"""The dispatcher: behaviour check with fake tool servers.

    python3 dispatch_bench.py check BINARY [--seed N]

Three fake tool servers (Python threads) each answer one line per connection after the delay the line asks for,
and log when each call arrived and when its reply left. Started as `BINARY PORT WORKERS TIMEOUT`, the service must:
1. send every call of a random dependency graph exactly once, never before every call it waits for has replied,
   and return each reply in the batch's order;
2. run independent calls at once: a batch's time is close to the sum, over its rounds, of each round's longest
   delay, far below the sum of all delays;
3. send nothing for a batch with a cycle, an unknown or repeated id, a newline in a line, or more than 64 calls,
   and answer `?`;
4. report "connect" for a port with no server, "no reply" for a server that closes or times out, "not UTF-8",
   and "dependency failed" for every call waiting on a failed one.
Exit code 0 when every check holds.
"""
from __future__ import annotations

import argparse
import json
import random
import socket
import socketserver
import subprocess
import sys
import threading
import time

LOG: list[tuple[str, float, float]] = []   # (call id, arrived, replied)
LOG_LOCK = threading.Lock()


class Tool(socketserver.StreamRequestHandler):
    def handle(self):
        line = self.rfile.readline().decode("utf-8").rstrip("\n")
        arrived = time.monotonic()
        kind, cid, delay = line.split(" ")[:3]
        time.sleep(int(delay) / 1000)
        if kind == "close":
            with LOG_LOCK:
                LOG.append((cid, arrived, time.monotonic()))
            return
        reply = (b"\xff\xfe bad" if kind == "binary" else f"done {cid} {line}".encode("utf-8"))
        with LOG_LOCK:
            LOG.append((cid, arrived, time.monotonic()))
        self.wfile.write(reply + b"\n")


class Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_tools(base: int) -> list[int]:
    ports = []
    for k in range(3):
        srv = Server(("127.0.0.1", base + k), Tool)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        ports.append(base + k)
    return ports


class Client:
    def __init__(self, port: int):
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.file = self.sock.makefile("rb")

    def ask(self, line: str) -> str:
        self.sock.sendall(line.encode("utf-8") + b"\n")
        return self.file.readline().decode("utf-8").rstrip("\n")

    def close(self):
        self.file.close()
        self.sock.close()


def start(binary: str, port: int, workers: int, timeout: int) -> subprocess.Popen:
    proc = subprocess.Popen([binary, str(port), str(workers), str(timeout)])
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("the service did not start")


def rounds(calls: list[dict]) -> list[list[str]]:
    """The calls grouped by the round they run in (each after its dependencies)."""
    placed: dict[str, int] = {}
    while len(placed) < len(calls):
        for c in calls:
            if c["id"] not in placed and all(d in placed for d in c.get("after", [])):
                placed[c["id"]] = 1 + max((placed[d] for d in c.get("after", [])), default=-1)
    out: list[list[str]] = [[] for _ in range(max(placed.values()) + 1)]
    for cid, r in placed.items():
        out[r].append(cid)
    return out


def check(binary: str, seed: int) -> int:
    r = random.Random(seed)
    problems: list[str] = []
    base = 8100 + (seed % 20) * 10
    tools = start_tools(base)
    port = base + 9
    proc = start(binary, port, 4, 2)
    parallel_gain = []
    try:
        c = Client(port)
        # 1 and 2: random dependency graphs
        for b in range(40):
            n = r.randint(1, 12)
            calls = []
            for i in range(n):
                cid = f"b{b}c{i}"
                delay = r.choice([0, 5, 20, 60, 120])
                call = {"id": cid, "port": r.choice(tools), "line": f"ok {cid} {delay} payload é {r.random()}"}
                deps = [f"b{b}c{j}" for j in range(i) if r.random() < 0.25]
                if deps or r.random() < 0.5:
                    call["after"] = deps
                calls.append(call)
            order = list(calls)
            r.shuffle(order)
            with LOG_LOCK:
                LOG.clear()
            t0 = time.monotonic()
            answer = c.ask("B " + json.dumps(order, ensure_ascii=r.random() < 0.5))
            took = time.monotonic() - t0
            reply = json.loads(answer)
            want = [{"id": x["id"], "reply": f"done {x['id']} {x['line']}"} for x in order]
            if reply != {"results": want}:
                problems.append(f"batch {b}: wrong replies")
            with LOG_LOCK:
                log = {cid: (a, e) for cid, a, e in LOG}
                sent = [cid for cid, _, _ in LOG]
            if sorted(sent) != sorted(x["id"] for x in calls):
                problems.append(f"batch {b}: sent {len(sent)} calls for {n}, or some twice")
            for x in calls:
                for d in x.get("after", []):
                    if x["id"] in log and d in log and log[x["id"]][0] < log[d][1]:
                        problems.append(f"batch {b}: {x['id']} arrived before {d} replied")
            delays = {x["id"]: int(x["line"].split()[2]) for x in calls}
            critical = sum(max(delays[cid] for cid in rnd) for rnd in rounds(calls)) / 1000
            serial = sum(delays.values()) / 1000
            if took > critical + 0.25:
                problems.append(f"batch {b}: took {took:.3f} s, its rounds need {critical:.3f} s")
            if serial > 0:
                parallel_gain.append((serial, took))
        # 3: refused batches send nothing
        bad = [
            [{"id": "x", "port": tools[0], "line": "ok x 0", "after": ["y"]},
             {"id": "y", "port": tools[0], "line": "ok y 0", "after": ["x"]}],
            [{"id": "x", "port": tools[0], "line": "ok x 0", "after": ["nope"]}],
            [{"id": "x", "port": tools[0], "line": "ok x 0"}, {"id": "x", "port": tools[0], "line": "ok x 0"}],
            [{"id": "x", "port": tools[0], "line": "ok x\n0"}],
            [{"id": f"m{i}", "port": tools[0], "line": f"ok m{i} 0"} for i in range(65)],
            [{"id": "x", "port": 0, "line": "ok x 0"}],
            [{"id": "x", "line": "ok x 0"}],
            {"id": "x"},
        ]
        for k, batch in enumerate(bad):
            with LOG_LOCK:
                LOG.clear()
            answer = c.ask("B " + json.dumps(batch))
            with LOG_LOCK:
                count = len(LOG)
            if answer != "?" or count:
                problems.append(f"bad batch {k}: {answer[:60]!r}, {count} calls sent")
        for line in ["", "B", "B [", "X []", "B []"]:
            answer = c.ask(line)
            want = '{"results":[]}' if line == "B []" else "?"
            if answer != want:
                problems.append(f"{line!r}: {answer!r}, wanted {want!r}")
        # 4: failures and their dependents
        batch = [
            {"id": "dead", "port": base + 8, "line": "ok dead 0"},
            {"id": "after_dead", "port": tools[0], "line": "ok after_dead 0", "after": ["dead"]},
            {"id": "closes", "port": tools[1], "line": "close closes 0"},
            {"id": "slow", "port": tools[1], "line": "ok slow 3000"},
            {"id": "binary", "port": tools[2], "line": "binary binary 0"},
            {"id": "chain", "port": tools[2], "line": "ok chain 0", "after": ["after_dead"]},
            {"id": "fine", "port": tools[0], "line": "ok fine 0"},
        ]
        reply = json.loads(c.ask("B " + json.dumps(batch)))
        want = {"results": [
            {"id": "dead", "error": "connect"},
            {"id": "after_dead", "error": "dependency failed"},
            {"id": "closes", "error": "no reply"},
            {"id": "slow", "error": "no reply"},
            {"id": "binary", "error": "not UTF-8"},
            {"id": "chain", "error": "dependency failed"},
            {"id": "fine", "reply": "done fine ok fine 0"},
        ]}
        if reply != want:
            problems.append(f"failures: {json.dumps(reply)[:300]}")
        c.close()
    finally:
        proc.kill()
        proc.wait()
    serial = sum(s for s, _ in parallel_gain)
    took = sum(t for _, t in parallel_gain)
    print(f"seed {seed}: 40 random batches (the calls' delays add to {serial:.2f} s, the batches took {took:.2f} s), "
          f"8 refused batches, the failure cases; problems {len(problems)}")
    for p in problems[:20]:
        print("  ", p)
    return 0 if not problems else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["check"])
    ap.add_argument("binary")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    return check(a.binary, a.seed)


if __name__ == "__main__":
    sys.exit(main())
