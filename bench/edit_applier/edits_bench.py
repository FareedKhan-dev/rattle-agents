"""Test bench for the edit applier: requests, the expected replies, a byte-for-byte check and timing.

Uses the standard library only. The reference below is the contract in plain Python, written
from the spec (`services/edit_applier/specs/Lib.antt`), not from either implementation:
    a place `at` holds `old` when text[at : at + len(old)] == old (places may overlap);
    no place: N; two or more places: M; exactly one: A and text[:at] + new + text[at + len(old):].
A request is three 8-byte little-endian lengths (file, old, new) and those bytes; a reply is `A` with an 8-byte
length and the edited file, `N`, `M`, or `B` for a malformed request, after which nothing more is read.

    python3 edits_bench.py gen   cases.req cases.exp [--n 20000] [--seed 0]
    python3 edits_bench.py check cases.req cases.exp BINARY [BINARY ...]
    python3 edits_bench.py time  cases.req BINARY [--repeat 7]
"""
from __future__ import annotations

import argparse
import random
import statistics
import struct
import subprocess
import sys
import time


def request(text: bytes, old: bytes, new: bytes) -> bytes:
    return struct.pack("<QQQ", len(text), len(old), len(new)) + text + old + new


def places(text: bytes, old: bytes) -> list[int]:
    """Every place that holds `old`, overlaps included, stopping at the second (all the contract needs)."""
    out, start = [], 0
    while len(out) < 2:
        at = text.find(old, start)
        if at < 0:
            break
        out.append(at)
        start = at + 1
    return out


def expected(stream: bytes) -> bytes:
    """The reply stream the contract demands for a request stream, malformed tails included."""
    out, rest = bytearray(), memoryview(stream)
    while len(rest) > 0:
        if len(rest) < 24:
            out += b"B"
            break
        lt, lo, ln = struct.unpack("<QQQ", bytes(rest[:24]))
        body = rest[24:]
        if lt > len(body) or lo > len(body) - lt or ln > len(body) - lt - lo:
            out += b"B"
            break
        text, old, new = bytes(body[:lt]), bytes(body[lt:lt + lo]), bytes(body[lt + lo:lt + lo + ln])
        found = places(text, old)
        if not found:
            out += b"N"
        elif len(found) > 1:
            out += b"M"
        else:
            at = found[0]
            edited = text[:at] + new + text[at + len(old):]
            out += b"A" + struct.pack("<Q", len(edited)) + edited
        rest = body[lt + lo + ln:]
    return bytes(out)


# ---- request generator: the cases that break edit tools, plus plain random ones ----
WORDS = [b"def", b"return", b"self", b"value", b"if", b"for", b"in", b"x", b"y", b"(", b")", b":", b"=", b"+",
         b"\n", b"    ", b"\t", b"#", b"name", b"items", b"0", b"1", b"None", b"import", b"class"]


def code_like(rng: random.Random, n_tokens: int) -> bytes:
    return b" ".join(rng.choice(WORDS) for _ in range(n_tokens))


def one_case(rng: random.Random) -> tuple[str, bytes]:
    kind = rng.choice(["unique", "unique", "missing", "repeated", "whitespace_drift", "overlap", "empty_old",
                       "old_longer", "binary", "at_edges", "large"])
    text = code_like(rng, rng.randint(5, 400))
    if kind == "large":
        text = code_like(rng, rng.randint(20_000, 60_000))
    span_start = rng.randrange(len(text))
    span = text[span_start:span_start + rng.randint(1, 120)]
    new = code_like(rng, rng.randint(0, 30))
    if kind in ("unique", "large"):
        old = span
    elif kind == "missing":
        old = span + b"\x00not-in-file\x00"
    elif kind == "repeated":
        text = text + b"\n" + span + b"\n"
        old = span
    elif kind == "whitespace_drift":
        old = span.replace(b"    ", b"  ").replace(b"\t", b"    ")
    elif kind == "overlap":
        text, old = b"ab" + b"a" * rng.randint(2, 50) + b"ba", b"aa"
    elif kind == "empty_old":
        old = b""
        if rng.random() < 0.2:
            text = b""
    elif kind == "old_longer":
        old = text + b"x"
    elif kind == "binary":
        text = bytes(rng.randrange(256) for _ in range(rng.randint(0, 3000)))
        old = text[len(text) // 3: len(text) // 3 + rng.randint(1, 16)] if text else b"\xff"
        new = bytes(rng.randrange(256) for _ in range(rng.randint(0, 64)))
    else:  # at_edges
        old = text[: rng.randint(1, 20)] if rng.random() < 0.5 else text[-rng.randint(1, 20):]
    return kind, request(text, old, new)


def cmd_gen(a) -> None:
    rng = random.Random(a.seed)
    parts, kinds = [], {}
    for _ in range(a.n):
        kind, req = one_case(rng)
        kinds[kind] = kinds.get(kind, 0) + 1
        parts.append(req)
    if a.malformed_tail:
        parts.append(struct.pack("<QQ", 5, 1))  # 16 bytes: a header cut short
    stream = b"".join(parts)
    with open(a.req, "wb") as f:
        f.write(stream)
    exp = expected(stream)
    with open(a.exp, "wb") as f:
        f.write(exp)
    print(f"{a.n} requests ({len(stream):,} bytes), expected replies {len(exp):,} bytes; kinds {dict(sorted(kinds.items()))}")


def run(binary: str, stream: bytes) -> tuple[bytes, int, float]:
    t0 = time.perf_counter()
    p = subprocess.run([binary], input=stream, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    return p.stdout, p.returncode, time.perf_counter() - t0


def first_difference(a: bytes, b: bytes) -> int:
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i
    return min(len(a), len(b))


def cmd_check(a) -> None:
    stream = open(a.req, "rb").read()
    exp = open(a.exp, "rb").read()
    want_status = 1 if exp.endswith(b"B") else 0
    bad = 0
    for binary in a.binaries:
        got, code, secs = run(binary, stream)
        same = got == exp
        print(f"{binary}: replies {'EQUAL' if same else 'DIFFER'} to the contract's ({len(got):,} bytes), "
              f"exit {code} (want {want_status}), {secs:.3f} s")
        if not same:
            bad += 1
            print(f"   first difference at byte {first_difference(got, exp):,}")
        if code != want_status:
            bad += 1
    sys.exit(1 if bad else 0)


def cmd_time(a) -> None:
    stream = open(a.req, "rb").read()
    for binary in a.binaries:
        runs = [run(binary, stream)[2] for _ in range(a.repeat)]
        print(f"{binary}: median {statistics.median(runs):.4f} s over {a.repeat} runs "
              f"(min {min(runs):.4f}, max {max(runs):.4f})")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen")
    g.add_argument("req")
    g.add_argument("exp")
    g.add_argument("--n", type=int, default=20000)
    g.add_argument("--seed", type=int, default=0)
    g.add_argument("--malformed-tail", action="store_true")
    c = sub.add_parser("check")
    c.add_argument("req")
    c.add_argument("exp")
    c.add_argument("binaries", nargs="+")
    t = sub.add_parser("time")
    t.add_argument("req")
    t.add_argument("binaries", nargs="+")
    t.add_argument("--repeat", type=int, default=7)
    a = ap.parse_args()
    {"gen": cmd_gen, "check": cmd_check, "time": cmd_time}[a.cmd](a)


if __name__ == "__main__":
    main()
