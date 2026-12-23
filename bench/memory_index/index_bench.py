"""The keyword memory: behaviour check against a brute-force ranking.

    python3 index_bench.py check BINARY [--seed N] [--memories N]

The reference scores every memory for every query with the service's stated integer BM25 (written here from its
description, not its code), sorts by score (higher first, then the earlier memory) and keeps the top k with a
score above 0. The service, started as `BINARY PORT WORKERS MAX_MEMORIES`, must return exactly those ids and
scores for every query, also while 8 clients query at once, refuse with `F` past MAX_MEMORIES, and answer `?` to
bad lines. Exit code 0 when every check holds.
"""
from __future__ import annotations

import argparse
import random
import socket
import subprocess
import sys
import threading
import time

SMALL = [0, 0, 16, 25, 32, 37, 41, 45]
FRACTION = [0, 3, 5, 8, 10, 12, 13, 15]
U64 = 2 ** 64 - 1


def log2_16(x: int) -> int:
    if x < 8:
        return SMALL[x]
    n = x.bit_length() - 1
    return min(n * 16, U64) + FRACTION[(x >> (n - 3)) % 8]


def words(text: bytes) -> list[bytes]:
    out, word = [], bytearray()
    for b in text:
        if 65 <= b <= 90:
            word.append(b + 32)
        elif 97 <= b <= 122 or 48 <= b <= 57 or b >= 0x80:
            word.append(b)
        elif word:
            out.append(bytes(word))
            word = bytearray()
    if word:
        out.append(bytes(word))
    return out


def sat(x: int) -> int:
    return min(x, U64)


class Reference:
    def __init__(self):
        self.docs: list[dict[bytes, int]] = []
        self.lengths: list[int] = []
        self.df: dict[bytes, int] = {}

    def add(self, text: bytes) -> int:
        counts: dict[bytes, int] = {}
        for w in words(text):
            counts[w] = counts.get(w, 0) + 1
        for w in counts:
            self.df[w] = self.df.get(w, 0) + 1
        self.docs.append(counts)
        self.lengths.append(len(text))
        return len(self.docs) - 1

    def query(self, text: bytes, k: int) -> list[tuple[int, int]]:
        n = len(self.docs)
        total = sum(self.lengths) or 1
        high = log2_16(sat(sat(2 * n) + 2))
        terms = []
        for w in words(text):
            if w in self.df and w not in terms:
                terms.append(w)
        scores = [0] * n
        for w in terms:
            low = log2_16(sat(sat(2 * self.df[w]) + 1))
            if high <= low:
                continue
            idf = high - low
            for d, counts in enumerate(self.docs):
                tf = counts.get(w, 0)
                if tf == 0:
                    continue
                norm = sat(300 + sat(sat(self.lengths[d] * 900) * n) // total)
                denominator = sat(sat(tf * 1000) + norm)
                part = sat(sat(tf * 2200) * 1024) // denominator
                scores[d] = sat(scores[d] + sat(idf * part))
        ranked = sorted((d for d in range(n) if scores[d] > 0), key=lambda d: (-scores[d], d))
        return [(d, scores[d]) for d in ranked[:k]]


VOCAB = [b"deploy", b"bug", b"fix", b"user", b"prefers", b"python", b"rust", b"meeting", b"tuesday", b"api",
         b"key", b"rotate", b"cache", b"latency", b"budget", b"report", b"draft", b"review", b"caf\xc3\xa9",
         b"\xe6\x95\xb0\xe6\x8d\xae", b"Q3", b"2026", b"v2", b"agent", b"memory", b"the", b"a", b"of", b"to"]


def sentence(r: random.Random) -> bytes:
    parts = []
    for _ in range(r.randint(1, 30)):
        w = r.choice(VOCAB) if r.random() < 0.8 else bytes(r.choice(b"abcdefgh") for _ in range(r.randint(1, 6)))
        if r.random() < 0.2:
            w = w.upper()
        parts.append(w)
    seps = [b" ", b", ", b". ", b" - ", b"\t", b"/"]
    return b"".join(p + r.choice(seps) for p in parts).strip()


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


def start(binary: str, port: int, workers: int, max_memories: int) -> subprocess.Popen:
    proc = subprocess.Popen([binary, str(port), str(workers), str(max_memories)])
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("the service did not start")


def encode(best: list[tuple[int, int]]) -> bytes:
    return b"T %d" % len(best) + b"".join(b" %d %d" % (d, s) for d, s in best)


def check(binary: str, seed: int, memories: int) -> int:
    r = random.Random(seed)
    problems: list[str] = []
    port = 7950 + seed % 40
    proc = start(binary, port, 8, memories)
    queries = 0
    try:
        c = Client(port)
        ref = Reference()
        for i in range(memories):
            text = sentence(r)
            want = b"I %d" % ref.add(text)
            answer = c.ask(b"A " + text)
            if answer != want:
                problems.append(f"add {i}: {answer!r}, wanted {want!r}")
                break
            if i % 50 == 49:  # queries as the index grows
                for _ in range(5):
                    k = r.randint(1, 100)
                    q = sentence(r)
                    want = encode(ref.query(q, k))
                    answer = c.ask(b"Q %d %s" % (k, q))
                    queries += 1
                    if answer != want:
                        problems.append(f"query after {i + 1}: {answer[:80]!r}, wanted {want[:80]!r}")
        if c.ask(b"A one more") != b"F":
            problems.append("no F past MAX_MEMORIES")
        for line in [b"", b"Q", b"Q 0 bug", b"Q 101 bug", b"Q x bug", b"Z", b"A"]:
            answer = c.ask(line)
            want = b"?" if line != b"A" else b"?"
            if answer != want:
                problems.append(f"{line!r}: {answer!r}, wanted {want!r}")
        c.close()

        # 8 clients at once, each checking its own queries against the reference
        def worker(k: int, out: list):
            rr = random.Random(seed * 77 + k)
            cc = Client(port)
            for _ in range(60):
                kk, q = rr.randint(1, 20), sentence(rr)
                if cc.ask(b"Q %d %s" % (kk, q)) != encode(ref.query(q, kk)):
                    out.append(f"thread {k}: wrong ranking")
            cc.close()
        thread_problems: list[str] = []
        threads = [threading.Thread(target=worker, args=(k, thread_problems)) for k in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        problems.extend(thread_problems)
    finally:
        proc.kill()
        proc.wait()
    print(f"seed {seed}: {memories} memories, {queries} queries as it grew plus 8 x 60 at once; "
          f"problems {len(problems)}")
    for p in problems[:20]:
        print("  ", p)
    return 0 if not problems else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["check"])
    ap.add_argument("binary")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--memories", type=int, default=1500)
    a = ap.parse_args()
    return check(a.binary, a.seed, a.memories)


if __name__ == "__main__":
    sys.exit(main())
