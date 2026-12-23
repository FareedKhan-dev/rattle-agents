"""The fair queue: behaviour check.

    python3 queue_bench.py check BINARY [--seed N]

Started as `BINARY PORT WORKERS PROGRAMS MAX_WAITING`, the service must:
1. hand out requests in least-attained-service order (ties by arrival), exactly as a Python reference does, over a
   random single-client script of submits, takes, finishes and cancels;
2. with 8 submitters and 4 dispatchers at once, hand out every accepted request exactly once (none lost, none
   duplicated), with the counts `L` adding up;
3. refuse with `F` past MAX_WAITING, `U` for a finish or cancel of a request in the wrong state, `?` for junk.
Exit code 0 when every check holds.
"""
from __future__ import annotations

import argparse
import random
import socket
import subprocess
import sys
import threading
import time


class Client:
    def __init__(self, port: int):
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.file = self.sock.makefile("rb")

    def ask(self, line: bytes) -> bytes:
        self.sock.sendall(line + b"\n")
        return self.file.readline().rstrip(b"\n")

    def close(self):
        self.file.close()
        self.sock.close()


def start(binary: str, port: int, workers: int, programs: int, max_waiting: int) -> subprocess.Popen:
    proc = subprocess.Popen([binary, str(port), str(workers), str(programs), str(max_waiting)])
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("the service did not start")


class Reference:
    """The queue's rules, written from its description."""

    def __init__(self, programs: int, max_waiting: int):
        self.attained = [0] * programs
        self.waiting: list[tuple[int, int, bytes]] = []
        self.running: dict[int, int] = {}
        self.next_id = 0
        self.max_waiting = max_waiting
        self.done = self.cancelled = self.accepted = 0

    def submit(self, program: int, payload: bytes) -> bytes:
        if program >= len(self.attained) or len(self.waiting) >= self.max_waiting:
            return b"F"
        rid = self.next_id
        self.next_id += 1
        self.accepted += 1
        self.waiting.append((rid, program, payload))
        return b"Q %d" % rid

    def take(self) -> bytes:
        if not self.waiting:
            return b"E"
        best = min(range(len(self.waiting)), key=lambda i: (self.attained[self.waiting[i][1]], i))
        rid, program, payload = self.waiting.pop(best)
        self.running[rid] = program
        return b"R %d %d %s" % (rid, program, payload)

    def finish(self, rid: int, used: int) -> bytes:
        if rid not in self.running:
            return b"U"
        program = self.running.pop(rid)
        self.attained[program] = min(self.attained[program] + used, 2 ** 64 - 1)
        self.done += 1
        return b"K"

    def cancel(self, rid: int) -> bytes:
        for i, (wid, _, _) in enumerate(self.waiting):
            if wid == rid:
                self.waiting.pop(i)
                self.cancelled += 1
                return b"K"
        return b"U"

    def counts(self) -> bytes:
        return b"L %d %d %d %d %d" % (len(self.waiting), len(self.running), self.done, self.cancelled,
                                      self.accepted)


def check(binary: str, seed: int) -> int:
    r = random.Random(seed)
    problems: list[str] = []
    port = 7800 + seed % 100
    # 1. One client, a random script, against the reference
    programs, max_waiting = 12, 40
    proc = start(binary, port, 2, programs, max_waiting)
    try:
        c = Client(port)
        ref = Reference(programs, max_waiting)
        issued: list[int] = []
        for step in range(4000):
            pick = r.random()
            if pick < 0.40:
                program = r.randrange(programs + 2)  # sometimes unknown
                payload = b"req %d %s" % (step, b"x" * r.randint(0, 12))
                line, want = b"S %d %s" % (program, payload), ref.submit(program, payload)
                if want.startswith(b"Q"):
                    issued.append(int(want[2:]))
            elif pick < 0.70:
                line, want = b"T", ref.take()
            elif pick < 0.90:
                rid = r.choice(issued) if issued and r.random() < 0.9 else r.randint(0, 10 ** 6)
                used = r.choice([0, 1, 5, 50, 500, r.randint(0, 10 ** 5)])
                line, want = b"D %d %d" % (rid, used), ref.finish(rid, used)
            elif pick < 0.97:
                rid = r.choice(issued) if issued else 0
                line, want = b"C %d" % rid, ref.cancel(rid)
            else:
                line, want = b"L", ref.counts()
            answer = c.ask(line)
            if answer != want:
                problems.append(f"step {step} {line[:40]!r}: {answer[:60]!r}, wanted {want[:60]!r}")
                break
        for line in [b"", b"S", b"S x y", b"D 1", b"D 1 2 3", b"C x", b"T 1", b"Q"]:
            answer = c.ask(line)
            if answer != b"?":
                problems.append(f"{line!r}: {answer!r}, wanted '?'")
        c.close()
    finally:
        proc.kill()
        proc.wait()

    # 2. Many clients at once: every accepted request taken exactly once
    proc = start(binary, port + 1, 8, 64, 10 ** 6)
    accepted: set[int] = set()
    taken: list[int] = []
    lock = threading.Lock()
    submitting = threading.Event()
    submitting.set()

    def submitter(k: int):
        rr = random.Random(seed * 100 + k)
        cc = Client(port + 1)
        for i in range(500):
            answer = cc.ask(b"S %d agent%d-%d" % (rr.randrange(64), k, i))
            if answer.startswith(b"Q "):
                with lock:
                    accepted.add(int(answer[2:]))
            else:
                with lock:
                    problems.append(f"submitter {k}: {answer!r}")
        cc.close()

    def dispatcher(k: int):
        rr = random.Random(seed * 200 + k)
        cc = Client(port + 1)
        while True:
            answer = cc.ask(b"T")
            if answer == b"E":
                if not submitting.is_set():
                    break
                time.sleep(0.001)
                continue
            rid = int(answer.split(b" ")[1])
            with lock:
                taken.append(rid)
            if cc.ask(b"D %d %d" % (rid, rr.randint(1, 100))) != b"K":
                with lock:
                    problems.append(f"dispatcher {k}: finish of {rid} refused")
        cc.close()

    subs = [threading.Thread(target=submitter, args=(k,)) for k in range(8)]
    disps = [threading.Thread(target=dispatcher, args=(k,)) for k in range(4)]
    for t in subs + disps:
        t.start()
    for t in subs:
        t.join()
    submitting.clear()
    for t in disps:
        t.join()
    if len(taken) != len(set(taken)):
        problems.append(f"{len(taken) - len(set(taken))} requests taken twice")
    if set(taken) != accepted:
        problems.append(f"{len(accepted - set(taken))} accepted requests never taken, "
                        f"{len(set(taken) - accepted)} taken but never accepted")
    c = Client(port + 1)
    answer = c.ask(b"L")
    want = b"L 0 0 %d 0 %d" % (len(accepted), len(accepted))
    if answer != want:
        problems.append(f"L after the run: {answer!r}, wanted {want!r}")
    c.close()
    proc.kill()
    proc.wait()

    print(f"seed {seed}: 4000-step script against the reference; {len(accepted)} requests through 8 submitters and "
          f"4 dispatchers, {len(taken)} taken; problems {len(problems)}")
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
