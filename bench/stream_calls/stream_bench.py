"""Test bench for the streaming parser: streams, the expected events, a byte-for-byte check, timing.

The model's tool calls look like this (Qwen3.5's chat template):

    <tool_call>
    <function=NAME>
    <parameter=KEY>
    VALUE
    </parameter>
    </function>
    </tool_call>

The service reads the generated text as it streams in and writes one event per call the moment `</function>`
arrives. A harness can start the tool then, without waiting for the turn to end. The reference here is an
independent batch parser: it scans the whole text with `bytes.find`. `wait_for_end.py` waits for the end
of the stream and then parses.

The rules both sides follow:
- text outside calls is skipped; a `<think>` ... `</think>` region is skipped, calls inside it included
  (the mode byte `T` means the stream starts inside one, as when the prompt ends with `<think>`);
- after `<tool_call>`, whitespace, then `<function=NAME>`; then any number of `<parameter=KEY>VALUE</parameter>`
  with whitespace between; then `</function>`, whitespace, `</tool_call>`;
- a NAME or KEY is 1 to 255 bytes with no newline and no `<`;
- a VALUE is every byte up to the first `</parameter>`, less one leading and one trailing newline. Its kind is 1
  when its first non-whitespace byte is `{` or `[` and it is one JSON value (the strict reader of crates/json),
  2 when it starts that way but is not, and 0 otherwise.

The events, numbers as 8-byte little-endian offsets into the stream:
- `C` call_start call_end name_start name_end count, then per parameter key_start key_end value_start value_end
  and a kind byte;
- `X` call_start error_offset, for a call that breaks the rules (the byte at error_offset is then read as text);
- `E` length state at the end, with state 0 in text, 1 in a thinking region, 2 inside a call.

Every arm reads one mode byte first (`T` when the stream starts inside a thinking region, `N` otherwise), then the
stream; offsets count from the stream's first byte. The arms: the Rattle service, `reparse.py` (early dispatch in
Python, which parses the text so far again after every piece, the way streaming parsers in Python serving code
commonly do), and `wait_for_end.py` (waits for the end, then parses once).

    python3 stream_bench.py gen   streams.req streams.exp [--n 2000] [--seed 0]
    python3 stream_bench.py check streams.req streams.exp BINARY [BINARY ...] [--splits 5]
    python3 stream_bench.py time  streams.req BINARY [--byte-us 900] [--repeat 5]
"""
from __future__ import annotations

import argparse
import json
import random
import struct
import subprocess
import sys
import threading
import time

WS = b" \t\n\r"
MAX_NAME = 255
MAX_DEPTH = 64


def u64(x: int) -> bytes:
    return struct.pack("<Q", x)


# ---- the strict JSON rule, as crates/json reads it ----

class _Bad(Exception):
    pass


def _depth(v) -> int:
    if isinstance(v, list):
        return 1 + max((_depth(x) for x in v), default=0)
    if isinstance(v, dict):
        return 1 + max((_depth(x) for x in v.values()), default=0)
    return 0


def _unicode_ok(v) -> bool:
    if isinstance(v, str):
        try:
            v.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True
    if isinstance(v, list):
        return all(_unicode_ok(x) for x in v)
    if isinstance(v, dict):
        return all(_unicode_ok(k) and _unicode_ok(x) for k, x in v.items())
    return True


def _keep_keys(pairs):
    return {"keys": [k for k, _ in pairs], "values": [x for _, x in pairs]}


def json_ok(text: bytes) -> bool:
    """Strict RFC 8259 with valid Unicode and depth 64, the reader's rule."""
    try:
        s = text.decode("utf-8")
    except UnicodeDecodeError:
        return False

    def bad_constant(_c):
        raise _Bad()

    try:
        v = json.loads(s, parse_constant=bad_constant)
        kept = json.loads(s, parse_constant=bad_constant, object_pairs_hook=_keep_keys)
    except (ValueError, _Bad, RecursionError):
        return False
    return _depth(v) <= MAX_DEPTH and _unicode_ok(v) and _unicode_ok(kept)


# ---- the reference: a batch parser over the whole stream ----

def _skip_ws(s: bytes, p: int) -> int:
    while p < len(s) and s[p] in WS:
        p += 1
    return p


def _expect(s: bytes, p: int, words: list[bytes]):
    """("match", word, end) or ("mismatch", offset) or ("eof",)."""
    alive, m, j = list(words), 0, p
    while True:
        for w in alive:
            if len(w) == m:
                return ("match", w, j)
        if j >= len(s):
            return ("eof",)
        alive = [w for w in alive if w[m] == s[j]]
        if not alive:
            return ("mismatch", j)
        m += 1
        j += 1


def _name(s: bytes, p: int):
    """("ok", end) with s[p:end] the name and s[end] == '>', or ("err", offset) or ("eof",)."""
    j = p
    while True:
        if j >= len(s):
            return ("eof",)
        c = s[j]
        if c == ord(">"):
            return ("err", j) if j == p else ("ok", j)
        if c in b"\n<" or j - p >= MAX_NAME:
            return ("err", j)
        j += 1


def _kind(raw: bytes) -> int:
    k = _skip_ws(raw, 0)
    if k >= len(raw) or raw[k] not in b"{[":
        return 0
    return 1 if json_ok(raw) else 2


def _call(s: bytes, k: int):
    """Parse the call whose `<tool_call>` starts at k. Returns (events, next_offset or None for end of stream,
    end state)."""
    out = bytearray()
    p = _skip_ws(s, k + len(b"<tool_call>"))
    r = _expect(s, p, [b"<function="])
    if r[0] == "eof":
        return out, None, 2
    if r[0] == "mismatch":
        return out + b"X" + u64(k) + u64(r[1]), r[1], 0
    name_start = r[2]
    r = _name(s, name_start)
    if r[0] != "ok":
        return (out, None, 2) if r[0] == "eof" else (out + b"X" + u64(k) + u64(r[1]), r[1], 0)
    name_end = r[1]
    p = name_end + 1
    params = []
    while True:
        p = _skip_ws(s, p)
        r = _expect(s, p, [b"<parameter=", b"</function>"])
        if r[0] == "eof":
            return out, None, 2
        if r[0] == "mismatch":
            return out + b"X" + u64(k) + u64(r[1]), r[1], 0
        if r[1] == b"</function>":
            p = r[2]
            out += b"C" + u64(k) + u64(p) + u64(name_start) + u64(name_end) + u64(len(params))
            for ks, ke, vs, ve, kind in params:
                out += u64(ks) + u64(ke) + u64(vs) + u64(ve) + bytes([kind])
            p = _skip_ws(s, p)
            r = _expect(s, p, [b"</tool_call>"])
            if r[0] == "eof":
                return out, None, 2
            if r[0] == "mismatch":
                return out + b"X" + u64(k) + u64(r[1]), r[1], 0
            return out, r[2], 0
        key_start = r[2]
        r = _name(s, key_start)
        if r[0] != "ok":
            return (out, None, 2) if r[0] == "eof" else (out + b"X" + u64(k) + u64(r[1]), r[1], 0)
        key_end = r[1]
        vs = key_end + 1
        if vs >= len(s):
            return out, None, 2
        if s[vs] == ord("\n"):
            vs += 1
        j = s.find(b"</parameter>", vs)
        if j < 0:
            return out, None, 2
        ve = j - 1 if j > vs and s[j - 1] == ord("\n") else j
        params.append((key_start, key_end, vs, ve, _kind(s[vs:j])))
        p = j + len(b"</parameter>")


def reference(s: bytes, in_think: bool = False) -> bytes:
    out, i, thinking = bytearray(), 0, in_think
    while True:
        if thinking:
            j = s.find(b"</think>", i)
            if j < 0:
                return bytes(out + b"E" + u64(len(s)) + b"\x01")
            i, thinking = j + len(b"</think>"), False
            continue
        a, t = s.find(b"<tool_call>", i), s.find(b"<think>", i)
        found = [x for x in (a, t) if x >= 0]
        if not found:
            return bytes(out + b"E" + u64(len(s)) + b"\x00")
        k = min(found)
        if k == t:
            i, thinking = t + len(b"<think>"), True
            continue
        events, nxt, state = _call(s, k)
        out += events
        if nxt is None:
            return bytes(out + b"E" + u64(len(s)) + bytes([state]))
        i = nxt


# ---- streams that look like an agent's turns ----

NAMES = [b"bash", b"read_file", b"edit", b"search", b"write_file", b"get_reservation_details", b"open"]
KEYS = [b"command", b"path", b"old_string", b"new_string", b"query", b"reservation_id", b"cursor", b"content"]


def _value(rng) -> bytes:
    c = rng.random()
    if c < 0.25:
        return rng.choice([b"ls -la src", b"src/main.py", b"ABC123", b"42", b"true", b"how to reverse a list"])
    if c < 0.45:
        return rng.choice([b"def f(a, b):\n    return a < b\n", b"if x<y and y>z:\n    pass", b"<div>hi</div>",
                           b"a </param b </parameter c", b"line one\n\nline three\n", b"\n"])
    if c < 0.75:
        v = {"k": rng.randrange(100), "items": [1, 2.5, "x\u00e9", None, True], "nested": {"a": [{}, []]}}
        return json.dumps(v, indent=rng.choice([None, 2])).encode()
    return rng.choice([b"{\"a\": 1,}", b"[1, 2", b"{\"a\": NaN}", b"[\"\\ud800\"]", b"{} {}", b"  [ ]  ", b"{\"x\": 01}"])


def _call_text(rng) -> bytes:
    parts = [b"<tool_call>", rng.choice([b"\n", b"", b" \n"]), b"<function=", rng.choice(NAMES), b">\n"]
    for _ in range(rng.randrange(0, 4)):
        parts += [b"<parameter=", rng.choice(KEYS), b">", rng.choice([b"\n", b""]), _value(rng),
                  rng.choice([b"\n", b"", b"\n\n"]), b"</parameter>\n"]
    parts += [b"</function>", rng.choice([b"\n", b""]), b"</tool_call>"]
    return b"".join(parts)


def _break(rng, b: bytes) -> bytes:
    """One small fault, as a model or a cut-off stream makes them."""
    b = bytearray(b)
    if not b:
        return bytes(b)
    k, i = rng.random(), rng.randrange(len(b))
    if k < 0.3:
        b = b[:i]
    elif k < 0.55:
        del b[i]
    elif k < 0.8:
        b.insert(i, rng.choice(b"<>/\n x"))
    else:
        b[i] = rng.choice(b"<>/=\nxp")
    return bytes(b)


def stream(rng) -> tuple[bytes, bool]:
    in_think = rng.random() < 0.15
    parts = []
    if in_think:
        parts.append(b"Let me think. <tool_call>\n<function=bash>\n</function>\n</tool_call>\n</think>\n\n")
    if rng.random() < 0.6:
        parts.append(rng.choice([b"I will look at the file first.\n\n", b"Sure.", b"", b"Use <b>bold</b> text. "]))
    if rng.random() < 0.1:
        parts.append(b"<think>hidden <tool_call></think>")
    for _ in range(rng.randrange(0, 4)):
        parts.append(_call_text(rng))
        parts.append(rng.choice([b"\n", b"", b"\n\nDone."]))
    s = b"".join(parts)
    if rng.random() < 0.3:
        s = _break(rng, s)
    return s, in_think


def cmd_gen(a) -> None:
    rng = random.Random(a.seed)
    req, exp = bytearray(), bytearray()
    for _ in range(a.n):
        s, in_think = stream(rng)
        req += u64(len(s)) + bytes([1 if in_think else 0]) + s
        e = reference(s, in_think)
        exp += u64(len(e)) + e
    open(a.req, "wb").write(req)
    open(a.exp, "wb").write(exp)
    print(f"{a.n} streams ({len(req):,} bytes), expected events {len(exp):,} bytes")


def _records(blob: bytes):
    i = 0
    while i < len(blob):
        (n,) = struct.unpack_from("<Q", blob, i)
        yield blob[i + 8:i + 8 + n]
        i += 8 + n


def _streams(path: str):
    blob = open(path, "rb").read()
    i = 0
    while i < len(blob):
        (n,) = struct.unpack_from("<Q", blob, i)
        yield blob[i + 9:i + 9 + n], blob[i + 8] == 1
        i += 9 + n


def command(binary: str) -> list[str]:
    """A Python arm runs under this interpreter; anything else is an executable."""
    return [sys.executable, binary] if binary.endswith(".py") else [binary]


def run(binary: str, s: bytes, in_think: bool, cuts: list[int], gap_s: float = 0.0) -> bytes:
    """Feed s to the binary in pieces cut at `cuts`, as a model server would stream it."""
    p = subprocess.Popen(command(binary), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    got = bytearray()
    reader = threading.Thread(target=lambda: got.extend(p.stdout.read()))
    reader.start()
    p.stdin.write(b"T" if in_think else b"N")
    last = 0
    for c in cuts + [len(s)]:
        if c > last:
            p.stdin.write(s[last:c])
            p.stdin.flush()
            last = c
            if gap_s:
                time.sleep(gap_s)
    p.stdin.close()
    reader.join()
    p.wait()
    return bytes(got)


def cmd_check(a) -> None:
    rng = random.Random(1)
    expected = list(_records(open(a.exp, "rb").read()))
    for binary in a.binaries:
        bad = 0
        total = 0
        for (s, in_think), e in zip(_streams(a.req), expected):
            for split in range(a.splits):
                cuts = sorted(rng.sample(range(1, len(s)), min(len(s) - 1, split * 3))) if len(s) > 1 else []
                got = run(binary, s, in_think, cuts)
                total += 1
                if got != e:
                    bad += 1
                    if bad <= 3:
                        print(f"  {binary}: mismatch on a stream of {len(s)} bytes, cuts {cuts[:6]}")
        print(f"{binary}: {total - bad} of {total} runs equal the reference")


def cmd_time(a) -> None:
    """Latency from the moment the byte that completes a call is written to the moment its event arrives, with
    the stream paced at --byte-us per byte (a decode rate)."""
    for binary in a.binaries:
        lags = []
        for s, in_think in list(_streams(a.req))[: a.limit]:
            ends = [m.end() for m in __import__("re").finditer(rb"</function>", s)]
            if not ends:
                continue
            for _ in range(a.repeat):
                p = subprocess.Popen(command(binary), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
                p.stdin.write(b"T" if in_think else b"N")
                seen = []

                def read_events():
                    while True:
                        tag = p.stdout.read(1)
                        if not tag:
                            return
                        seen.append((tag, time.perf_counter()))
                        if tag == b"C":
                            head = p.stdout.read(40)
                            (count,) = struct.unpack_from("<Q", head, 32)
                            p.stdout.read(33 * count)
                        elif tag == b"X":
                            p.stdout.read(16)
                        elif tag == b"E":
                            p.stdout.read(9)

                t = threading.Thread(target=read_events)
                t.start()
                written = {}
                for i in range(len(s)):
                    p.stdin.write(s[i:i + 1])
                    if i + 1 in ends:
                        written[i + 1] = time.perf_counter()
                    time.sleep(a.byte_us / 1e6)
                p.stdin.close()
                t.join()
                p.wait()
                calls = [ts for tag, ts in seen if tag == b"C"]
                for end_offset, ts in zip(sorted(written), calls):
                    lags.append((ts - written[end_offset]) * 1e6)
        lags.sort()
        if lags:
            print(f"{binary}: {len(lags)} calls, lag from last byte to event: median {lags[len(lags) // 2]:.0f} us, "
                  f"p90 {lags[int(len(lags) * 0.9)]:.0f} us")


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
    c.add_argument("--splits", type=int, default=5)
    t = sub.add_parser("time")
    t.add_argument("req")
    t.add_argument("binaries", nargs="+")
    t.add_argument("--byte-us", type=float, default=900.0)
    t.add_argument("--repeat", type=int, default=5)
    t.add_argument("--limit", type=int, default=200)
    a = ap.parse_args()
    {"gen": cmd_gen, "check": cmd_check, "time": cmd_time}[a.cmd](a)


if __name__ == "__main__":
    main()
