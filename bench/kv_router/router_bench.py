"""The router: behaviour check.

    python3 router_bench.py check BINARY [--seed N]

Started as `BINARY PORT WORKERS REPLICAS MAX_ENTRIES SLACK`, the service must answer exactly as this reference
of its rule does, over a random single-client script of conversations that grow turn by turn (so their prompts
share prefixes), finishes, bad lines and table overflows:
- find the longest leading run of the prompt's chained block hashes that some replica was last given (searching
  from the last block);
- take that replica if its load is at most the least load plus SLACK, else the least loaded (lowest index of
  equals), with 0 blocks matched;
- empty the table when the prompt's hashes would take it past MAX_ENTRIES, record the chosen replica for every
  hash (when they fit at all), and add 1 to its load.
Then 8 clients at once route and finish, and every load must come back to 0.
Exit code 0 when every check holds.
"""
from __future__ import annotations

import argparse
import hashlib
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


def start(binary: str, port: int, workers: int, replicas: int, max_entries: int, slack: int) -> subprocess.Popen:
    proc = subprocess.Popen([binary, str(port), str(workers), str(replicas), str(max_entries), str(slack)])
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("the service did not start")


def chain(blocks: list[bytes]) -> list[int]:
    """Chained 63-bit hashes: hash i covers blocks 0 to i."""
    out, h = [], b""
    for b in blocks:
        h = hashlib.blake2b(h + b, digest_size=8).digest()
        out.append(int.from_bytes(h, "big") >> 1)
    return out


class Reference:
    def __init__(self, replicas: int, max_entries: int, slack: int):
        self.owner: dict[int, int] = {}
        self.load = [0] * replicas
        self.max_entries, self.slack = max_entries, slack

    def route(self, hashes: list[int]) -> bytes:
        least_load = min(self.load)
        least = self.load.index(least_load)
        matched, candidate, found = len(hashes), least, False
        while matched > 0:
            if hashes[matched - 1] in self.owner:
                candidate, found = self.owner[hashes[matched - 1]], True
                break
            matched -= 1
        if found and self.load[candidate] <= least_load + self.slack:
            chosen = candidate
        else:
            chosen, matched = least, 0
        if len(self.owner) + len(hashes) > self.max_entries:
            self.owner.clear()
        if len(hashes) <= self.max_entries:
            for h in hashes:
                self.owner[h] = chosen
        self.load[chosen] += 1
        return b"A %d %d" % (chosen, matched)

    def finish(self, replica: int) -> bytes:
        if replica >= len(self.load) or self.load[replica] == 0:
            return b"U"
        self.load[replica] -= 1
        return b"K"


def check(binary: str, seed: int) -> int:
    r = random.Random(seed)
    problems: list[str] = []
    port = 7900 + seed % 50
    replicas, max_entries, slack = 4, 600, 2
    proc = start(binary, port, 2, replicas, max_entries, slack)
    hits = 0
    try:
        c = Client(port)
        ref = Reference(replicas, max_entries, slack)
        conversations: list[list[bytes]] = []
        in_flight: list[int] = []
        system = [b"system-%d" % i for i in range(r.randint(2, 6))]   # a shared system prompt
        for step in range(3000):
            pick = r.random()
            if pick < 0.6:
                if conversations and r.random() < 0.7:
                    conv = r.choice(conversations)       # the next turn of a conversation: its prefix grows
                    conv.extend(b"turn-%d-%d" % (step, j) for j in range(r.randint(1, 4)))
                else:
                    conv = list(system) + [b"user-%d" % step]
                    conversations.append(conv)
                hashes = chain(conv)
                want = ref.route(hashes)
                answer = c.ask(b"R " + b" ".join(b"%d" % h for h in hashes))
                if want.split()[2] != b"0":
                    hits += 1
                if answer == want:
                    in_flight.append(int(want.split()[1]))
            elif pick < 0.9 and in_flight:
                replica = in_flight.pop(r.randrange(len(in_flight)))
                want, answer = ref.finish(replica), c.ask(b"D %d" % replica)
            elif pick < 0.95:
                replica = r.randrange(replicas + 2)
                want, answer = ref.finish(replica), c.ask(b"D %d" % replica)
            else:
                line = r.choice([b"R", b"R x", b"R 1 2 x", b"D", b"D x", b"Q", b"R 99999999999999999999"])
                want, answer = b"?", c.ask(line)
            if answer != want:
                problems.append(f"step {step}: {answer[:60]!r}, wanted {want[:60]!r}")
                break
        c.close()
    finally:
        proc.kill()
        proc.wait()

    # Many clients at once: route and finish; every load returns to 0
    proc = start(binary, port + 1, 8, replicas, 10 ** 6, slack)
    try:
        def worker(k: int, out: list):
            rr = random.Random(seed * 10 + k)
            cc = Client(port + 1)
            conv = [b"sys"] + [b"k%d" % k]
            for i in range(300):
                conv.append(b"t%d" % i)
                answer = cc.ask(b"R " + b" ".join(b"%d" % h for h in chain(conv)))
                parts = answer.split()
                if len(parts) != 3 or parts[0] != b"A" or not 0 <= int(parts[1]) < replicas:
                    out.append(f"worker {k}: {answer!r}")
                    continue
                if cc.ask(b"D " + parts[1]) != b"K":
                    out.append(f"worker {k}: finish refused")
            cc.close()
        thread_problems: list[str] = []
        threads = [threading.Thread(target=worker, args=(k, thread_problems)) for k in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        problems.extend(thread_problems)
        c = Client(port + 1)
        loads = c.ask(b"L").split()[2:]
        if loads != [b"0"] * replicas:
            problems.append(f"loads after the run: {loads!r}")
        c.close()
    finally:
        proc.kill()
        proc.wait()

    print(f"seed {seed}: 3000-step script against the reference ({hits} prefix hits), 8 clients x 300 routes; "
          f"problems {len(problems)}")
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
