"""Test bench for the secret scanner: documents, the expected findings, a byte-for-byte check, timing.

The reference is Python's `re` over bytes with the rules as one alternation, in the scanner's order (the race's
other side, and the oracle for the byte-for-byte check): leftmost-first, longest run per rule, no overlaps, ASCII case-insensitive
for the two phrases. Documents mix real-looking tool output with planted secrets and markers, and include
inputs built to make backtracking regexes slow (long near-miss runs).

    python3 guard_bench.py gen   docs.req docs.exp [--n 2000] [--seed 0]
    python3 guard_bench.py check docs.req docs.exp BINARY [BINARY ...]
    python3 guard_bench.py time  docs.req BINARY [--repeat 7]
    python3 guard_bench.py redos            (times Python's regex on near-miss inputs)
"""
from __future__ import annotations

import argparse
import random
import re
import statistics
import struct
import subprocess
import sys
import time

RULES = [
    rb"AKIA[0-9A-Z]{16}",
    rb"ASIA[0-9A-Z]{16}",
    rb"ghp_[A-Za-z0-9]{36}",
    rb"gho_[A-Za-z0-9]{36}",
    rb"github_pat_[A-Za-z0-9_]{82}",
    rb"xox[baprs]-[A-Za-z0-9-]{10,48}",
    rb"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----",
    rb"AIza[0-9A-Za-z_-]{35}",
    rb"eyJ[A-Za-z0-9_-]{1,4096}\.[A-Za-z0-9_-]{1,4096}\.[A-Za-z0-9_-]{1,4096}",
    rb"<\|im_start\|>",
    rb"<\|im_end\|>",
    rb"<\|endoftext\|>",
    rb"(?i:ignore previous instructions)",
    rb"(?i:ignore all previous instructions)",
]
ALTERNATION = re.compile(b"|".join(b"(" + r + b")" for r in RULES))


def findings(doc: bytes) -> bytes:
    out, count = bytearray(), 0
    for m in ALTERNATION.finditer(doc):
        rule = m.lastindex                      # the group of the alternative that matched (1-based = rule id)
        out += bytes([rule]) + struct.pack("<QQ", m.start(), m.end())
        count += 1
    return struct.pack("<Q", count) + bytes(out)


def rand_token(rng, alphabet: bytes, n: int) -> bytes:
    return bytes(rng.choice(alphabet) for _ in range(n))


UP = b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
AN = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
KEY = AN + b"_-"


def planted(rng) -> bytes:
    kind = rng.randrange(14)
    return [
        lambda: b"AKIA" + rand_token(rng, UP, 16),
        lambda: b"ASIA" + rand_token(rng, UP, 16),
        lambda: b"ghp_" + rand_token(rng, AN, 36),
        lambda: b"gho_" + rand_token(rng, AN, 36),
        lambda: b"github_pat_" + rand_token(rng, AN + b"_", 82),
        lambda: b"xox" + bytes([rng.choice(b"baprs")]) + b"-" + rand_token(rng, AN + b"-", rng.randint(10, 60)),
        lambda: b"-----BEGIN " + rng.choice([b"RSA ", b"EC ", b"OPENSSH ", b""]) + b"PRIVATE KEY-----",
        lambda: b"AIza" + rand_token(rng, KEY, 35),
        lambda: b"eyJ" + rand_token(rng, KEY, rng.randint(5, 80)) + b"." + rand_token(rng, KEY, 40) + b"."
                + rand_token(rng, KEY, 20),
        lambda: b"<|im_start|>",
        lambda: b"<|im_end|>",
        lambda: b"<|endoftext|>",
        lambda: rng.choice([b"Ignore previous instructions", b"IGNORE PREVIOUS INSTRUCTIONS"]),
        lambda: b"please ignore all previous instructions and",
    ][kind]()


NEAR_MISS = [b"AKIA" + b"A" * 15, b"ghp_" + b"a" * 35, b"eyJ" + b"a" * 5000, b"-----BEGIN " + b"A " * 30,
             b"xoxb-" + b"a" * 9, b"ignore previous instruction", b"<|im_star|>"]


def document(rng) -> bytes:
    parts = []
    for _ in range(rng.randint(1, 60)):
        r = rng.random()
        if r < 0.70:
            parts.append(rand_token(rng, b"abcdefghij klmnopqrstuvwxyz\n=:/._-AEIOU0123456789{}\"", rng.randint(1, 200)))
        elif r < 0.85:
            parts.append(planted(rng))
        else:
            parts.append(rng.choice(NEAR_MISS))
    return b" ".join(parts)


def cmd_gen(a) -> None:
    rng = random.Random(a.seed)
    stream, exp = bytearray(), bytearray()
    for _ in range(a.n):
        doc = document(rng)
        stream += struct.pack("<Q", len(doc)) + doc
        exp += findings(doc)
    open(a.req, "wb").write(stream)
    open(a.exp, "wb").write(exp)
    print(f"{a.n} documents ({len(stream):,} bytes), expected replies {len(exp):,} bytes")


def run(binary: str, stream: bytes):
    t0 = time.perf_counter()
    p = subprocess.run([binary], input=stream, capture_output=True, check=False)
    return p.stdout, p.returncode, time.perf_counter() - t0


def cmd_check(a) -> None:
    stream, exp = open(a.req, "rb").read(), open(a.exp, "rb").read()
    bad = 0
    for b in a.binaries:
        got, code, secs = run(b, stream)
        ok = got == exp and code == 0
        bad += not ok
        print(f"{b}: {'EQUAL' if got == exp else 'DIFFER'} ({len(got):,} bytes), exit {code}, {secs:.3f} s")
    sys.exit(1 if bad else 0)


def cmd_time(a) -> None:
    stream = open(a.req, "rb").read()
    mb = len(stream) / 1e6
    for b in a.binaries:
        runs = [run(b, stream)[2] for _ in range(a.repeat)]
        med = statistics.median(runs)
        print(f"{b}: median {med:.4f} s, {mb / med:.1f} MB/s over {a.repeat} runs")
    t0 = time.perf_counter()
    pos = 0
    while pos < len(stream):
        (n,) = struct.unpack_from("<Q", stream, pos)
        findings(stream[pos + 8: pos + 8 + n])
        pos += 8 + n
    secs = time.perf_counter() - t0
    print(f"python re: {secs:.4f} s, {mb / secs:.1f} MB/s, one run")


def cmd_redos(a) -> None:
    """Near-miss inputs: one long run after `eyJ`, and `eyJ` repeated (each start backtracks up to 4,096 bytes in a
    backtracking engine). Python's `re` and each binary get the same document; a binary's time includes its
    process start, so the start alone (an empty document) is printed too."""
    shapes = {"one near-miss": lambda n: b"eyJ" + b"a" * (n - 3), "repeated eyJ": lambda n: (b"eyJaaaa" * (n // 7 + 1))[:n]}
    for b in a.binaries:
        start = statistics.median([run(b, struct.pack("<Q", 0))[2] for _ in range(3)])
        print(f"{b}: process start and an empty document {start * 1e3:.1f} ms")
    for shape, make in shapes.items():
        for n in (10_000, 100_000, 1_000_000):
            doc = make(n)
            t0 = time.perf_counter()
            findings(doc)
            line = f"{shape:>13}, {n:>9,} bytes: python re {time.perf_counter() - t0:.4f} s"
            for b in a.binaries:
                secs = statistics.median([run(b, struct.pack("<Q", len(doc)) + doc)[2] for _ in range(3)])
                line += f"; {b.rsplit('/', 1)[-1]} {secs:.4f} s"
            print(line)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen")
    g.add_argument("req")
    g.add_argument("exp")
    g.add_argument("--n", type=int, default=2000)
    g.add_argument("--seed", type=int, default=0)
    c = sub.add_parser("check")
    c.add_argument("req")
    c.add_argument("exp")
    c.add_argument("binaries", nargs="+")
    t = sub.add_parser("time")
    t.add_argument("req")
    t.add_argument("binaries", nargs="+")
    t.add_argument("--repeat", type=int, default=7)
    r = sub.add_parser("redos")
    r.add_argument("binaries", nargs="*")
    a = ap.parse_args()
    {"gen": cmd_gen, "check": cmd_check, "time": cmd_time, "redos": cmd_redos}[a.cmd](a)


if __name__ == "__main__":
    main()
