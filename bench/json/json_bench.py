"""The JSON crate's documents (`parse`, then `push_value`) against Python's own parser.

    python3 json_bench.py gen   texts.req texts.exp [--n 30000] [--seed 0]
    python3 json_bench.py check texts.req texts.exp BINARY [BINARY ...]

`gen` writes texts (valid ones in many shapes, broken ones, and hand-picked edge cases) as 8-byte little-endian
lengths each followed by a text, and for each text the line a correct probe writes: the compact form (no
whitespace, strings re-escaped as `push_string` does, numbers as written, members in order with duplicates kept),
or `X` when the strict rule refuses the text. The strict rule is `json_ok` from the streaming parser's bench (RFC 8259, valid
Unicode, no NaN or Infinity, depth at most 64). `check` runs each binary on all the texts at once and compares the
lines. Every text here is generated.
"""
from __future__ import annotations

import argparse
import json
import random
import struct
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "stream_calls"))
from stream_bench import json_ok  # noqa: E402

SHORT = {'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b", "\f": "\\f"}


class Num(str):
    """A number kept exactly as written."""


class Obj:
    """An object's members in order, duplicates kept."""

    def __init__(self, pairs):
        self.pairs = pairs


def esc(s: str) -> str:
    return '"' + "".join(SHORT.get(c) or ("\\u%04x" % ord(c) if ord(c) < 0x20 else c) for c in s) + '"'


def compact(v) -> str:
    if isinstance(v, Obj):
        return "{" + ",".join(esc(k) + ":" + compact(x) for k, x in v.pairs) + "}"
    if isinstance(v, list):
        return "[" + ",".join(compact(x) for x in v) + "]"
    if isinstance(v, Num):
        return str(v)
    if isinstance(v, str):
        return esc(v)
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return "null"
    raise TypeError(type(v))


def expected(text: bytes) -> bytes:
    if not json_ok(text):
        return b"X\n"
    v = json.loads(text.decode("utf-8"), object_pairs_hook=Obj, parse_int=Num, parse_float=Num)
    return compact(v).encode("utf-8") + b"\n"


# ---- generating texts ----

SAFE = [chr(c) for c in range(0x20, 0x7F) if chr(c) not in '"\\']
JUNK = [b",", b"]", b"}", b"[", b"{", b'"', b"\\", b"\x00", b"\xff", b"\xc0", b"\xed", b"\xf4", b"0", b".", b"e",
        b"-", b"+", b" ", b":", b"NaN", b"Infinity", b"\\ud800", b"\\udc00", b"tru", b"01", b"\x1f", b"\\x",
        b"\\u12", b"\xef\xbb\xbf"]


def ws(rng: random.Random) -> str:
    return "" if rng.random() < 0.7 else "".join(rng.choice(" \t\n\r") for _ in range(rng.randint(1, 3)))


def raw_char(rng: random.Random) -> str:
    while True:
        c = rng.choice([rng.randint(0x80, 0x7FF), rng.randint(0x800, 0xFFFF), rng.randint(0x10000, 0x10FFFF)])
        if not 0xD800 <= c < 0xE000:
            return chr(c)


def gen_string(rng: random.Random) -> str:
    parts = []
    for _ in range(rng.randint(0, 8)):
        r = rng.random()
        if r < 0.35:
            parts.append("".join(rng.choice(SAFE) for _ in range(rng.randint(1, 6))))
        elif r < 0.5:
            parts.append(rng.choice(['\\"', "\\\\", "\\/", "\\b", "\\f", "\\n", "\\r", "\\t"]))
        elif r < 0.62:
            c = rng.randint(0x20, 0xFFFF)
            while 0xD800 <= c < 0xE000:
                c = rng.randint(0x20, 0xFFFF)
            parts.append(("\\u%04x" if rng.random() < 0.5 else "\\u%04X") % c)
        elif r < 0.7:
            c = rng.randint(0x10000, 0x10FFFF) - 0x10000
            parts.append("\\u%04x\\u%04x" % (0xD800 + (c >> 10), 0xDC00 + (c & 0x3FF)))
        elif r < 0.9:
            parts.append(raw_char(rng))
        else:
            parts.append("\\u%04x" % rng.randint(0, 0x1F))
    return '"' + "".join(parts) + '"'


def digits(rng: random.Random, lo: int, hi: int) -> str:
    return "".join(rng.choice("0123456789") for _ in range(rng.randint(lo, hi)))


def gen_number(rng: random.Random) -> str:
    s = rng.choice(["", "-"])
    s += "0" if rng.random() < 0.2 else str(rng.randint(1, 9)) + digits(rng, 0, 25)
    if rng.random() < 0.3:
        s += "." + digits(rng, 1, 10)
    if rng.random() < 0.2:
        s += rng.choice("eE") + rng.choice(["", "+", "-"]) + digits(rng, 1, 3)
    return s


def gen_value(rng: random.Random, depth: int, max_depth: int) -> str:
    if depth < max_depth and rng.random() < 0.4:
        if rng.random() < 0.5:
            items = [gen_value(rng, depth + 1, max_depth) for _ in range(rng.randint(0, 4))]
            return "[" + ws(rng) + ("," + ws(rng)).join(items) + ws(rng) + "]"
        keys = [gen_string(rng) for _ in range(rng.randint(1, 3))]
        members = [rng.choice(keys) + ws(rng) + ":" + ws(rng) + gen_value(rng, depth + 1, max_depth)
                   for _ in range(rng.randint(0, 4))]
        return "{" + ws(rng) + ("," + ws(rng)).join(members) + ws(rng) + "}"
    r = rng.random()
    if r < 0.4:
        return gen_string(rng)
    if r < 0.75:
        return gen_number(rng)
    return rng.choice(["true", "false", "null"])


def deep(rng: random.Random) -> str:
    d = rng.randint(58, 70)
    if rng.random() < 0.5:
        return "[" * d + gen_value(rng, 0, 0) + "]" * d
    return '{"k":' * d + gen_value(rng, 0, 0) + "}" * d


def mutate(rng: random.Random, t: bytes) -> bytes:
    for _ in range(rng.randint(1, 3)):
        r = rng.random()
        i = rng.randint(0, len(t))
        if r < 0.3 and t:
            t = t[:i] + t[i + 1:]
        elif r < 0.7:
            t = t[:i] + rng.choice(JUNK) + t[i:]
        elif r < 0.85 and t:
            t = t[:i]
        elif t:
            j = rng.randrange(len(t))
            t = t[:j] + t[j:j + 1] * 2 + t[j + 1:]
    return t


EDGES = [b"", b" ", b"0", b"-0", b"1e5", b"12 ", b" \t\n\r1", b'"\\u0000"', b'"\\ud83d\\ude00"', b'"\\ud800"',
         b'"\\udc00"', b"[1,]", b'{"a":1,}', b'{"a" 1}', b"[01]", b"[-]", b"[1.]", b"[.5]", b"[1e]", b"NaN",
         b"Infinity", b"-Infinity", b"[]", b"{}", b'"abc', b'"\x7f"', b"\xef\xbb\xbf[]", b'{"a":1,"a":2}',
         b'"\\/"', '"\u00e9"'.encode(), b'"\xc0\xaf"', b'"\xed\xa0\x80"', b'"\xf4\x90\x80\x80"', b'"\xf4\x8f\xbf\xbf"',
         b"[" * 64 + b"]" * 64, b"[" * 65 + b"]" * 65, b'{"":""}', b'[""]', b"tru", b"true false",
         b'"\x01"', b'"\\u001F"', b"1.0E+2", b"-0.0e-0", b'[1,{"x":[true,null,"\\"\\\\"]}]', b"[1 2]"]


def cmd_gen(a) -> None:
    rng = random.Random(a.seed)
    texts = list(EDGES)
    while len(texts) < a.n:
        r = rng.random()
        if r < 0.05:
            t = deep(rng).encode("utf-8")
        else:
            t = (ws(rng) + gen_value(rng, 0, rng.randint(0, 6)) + ws(rng)).encode("utf-8")
        texts.append(mutate(rng, t) if rng.random() < 0.45 else t)
    req = b"".join(struct.pack("<Q", len(t)) + t for t in texts)
    exp = b"".join(expected(t) for t in texts)
    open(a.req, "wb").write(req)
    open(a.exp, "wb").write(exp)
    valid = sum(1 for line in exp.split(b"\n")[:-1] if line != b"X")
    print(f"{len(texts)} texts ({len(req):,} bytes), {valid} valid, expected lines {len(exp):,} bytes")


def command(binary: str) -> list[str]:
    return [sys.executable, binary] if binary.endswith(".py") else [binary]


def cmd_check(a) -> None:
    req = open(a.req, "rb").read()
    want = open(a.exp, "rb").read().split(b"\n")[:-1]
    texts, i = [], 0
    while i < len(req):
        (n,) = struct.unpack_from("<Q", req, i)
        texts.append(req[i + 8:i + 8 + n])
        i += 8 + n
    for binary in a.binaries:
        run = subprocess.run(command(binary), input=req, capture_output=True, timeout=900)
        got = run.stdout.split(b"\n")[:-1]
        bad = [k for k in range(len(want)) if k >= len(got) or got[k] != want[k]]
        print(f"{binary}: exit {run.returncode}, {len(got)} lines for {len(want)} texts, "
              f"{len(want) - len(bad)} equal the reference")
        for k in bad[:5]:
            print(f"  text {k} {texts[k][:160]!r}\n    want {want[k][:160]!r}\n    got  "
                  f"{(got[k] if k < len(got) else b'(none)')[:160]!r}")


def main() -> None:
    sys.setrecursionlimit(10000)
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen")
    g.add_argument("req")
    g.add_argument("exp")
    g.add_argument("--n", type=int, default=30000)
    g.add_argument("--seed", type=int, default=0)
    c = sub.add_parser("check")
    c.add_argument("req")
    c.add_argument("exp")
    c.add_argument("binaries", nargs="+")
    a = ap.parse_args()
    {"gen": cmd_gen, "check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    main()
