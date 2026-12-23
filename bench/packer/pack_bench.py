"""The context packer: behaviour check against an independent Python reference.

    python3 pack_bench.py check BINARY [--seed N] [--sessions N]

The reference (`ref_reply`) is written from the service's stated rules:
- each message is written in canonical JSON: members sorted by their keys' UTF-8 bytes, strings as
  `json.dumps(s, ensure_ascii=False)` writes them, numbers as exact decimals in one spelling (memo_bench.exact),
  no whitespace; inside a message, a member named `arguments` whose value is a string holding JSON is rewritten as
  the string of that JSON's canonical form (as it decodes, when it is not JSON or has no canonical form);
- a tool message's content is kept whole up to the cap; past it, the head up to half the cap and the tail from
  half the cap before the end, both moved to character boundaries, with `\\n[... N bytes cut ...]\\n` between;
- before the cutoff a tool message's content is `[tool output elided: N bytes]` when that is shorter;
- the cutoff stays while the packed text fits the budget; past it, it moves forward until the text fits the lower
  mark, or to the end.

What is checked, on requests sent to BINARY's standard input in one stream:
1. every reply equals the reference's, byte for byte (cutoff, over flag, packed text);
2. while the cutoff stays, a turn's packed text, less its closing bracket, starts the next turn's (the prefix the
   model server caches is untouched);
3. the packed text fits the budget whenever the over flag is 0, and the cutoff never moves back;
4. the same history spelled another way (members shuffled, spacing, escapes, number forms, and `arguments`
   strings re-spelled) packs to the same bytes;
5. refusals: not JSON (1), not a request (2), a message that is not an object or has a repeated key (3).
Exit code 0 when every check holds.
"""
from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "memo_cache"))
from memo_bench import Num, exact, spell_number, spell_string, space  # noqa: E402

MAX_DEPTH = 64


class Obj(list):
    """A JSON object, as its members in order (repeated keys kept)."""


def parse(text: str):
    """Strict JSON: numbers as `Num`, objects as `Obj`; raises for what the JSON crate refuses."""
    def no_constant(name):
        raise ValueError(name)
    value = json.loads(text, parse_int=Num, parse_float=Num, parse_constant=no_constant, object_pairs_hook=Obj)
    check_strict(value, 0)
    return value


def check_strict(value, depth: int) -> None:
    """The JSON crate's limits: nesting at most 64 deep, and no lone surrogate in a string or key."""
    if depth > MAX_DEPTH:
        raise ValueError("too deep")
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, Obj):
        for k, v in value:
            k.encode("utf-8")
            check_strict(v, depth + 1)
    elif isinstance(value, list):
        for v in value:
            check_strict(v, depth + 1)


def push_string(s: bytes) -> bytes:
    out = bytearray(b'"')
    short = {0x22: b'\\"', 0x5C: b"\\\\", 0x0A: b"\\n", 0x0D: b"\\r", 0x09: b"\\t", 0x08: b"\\b", 0x0C: b"\\f"}
    for b in s:
        if b in short:
            out += short[b]
        elif b < 0x20:
            out += b"\\u00%02x" % b
        else:
            out.append(b)
    out += b'"'
    return bytes(out)


def first(obj: Obj, key: str):
    for k, v in obj:
        if k == key:
            return v
    return None


def canonical(value, depth: int) -> bytes | None:
    if depth > MAX_DEPTH:
        return None
    if isinstance(value, str):
        return push_string(value.encode("utf-8"))
    if isinstance(value, Num):
        e = exact(value.text)
        return None if e is None else e.encode()
    if isinstance(value, Obj):
        keys = [k for k, _ in value]
        if len(set(keys)) != len(keys):
            return None
        parts = []
        for k, v in sorted(value, key=lambda kv: kv[0].encode("utf-8")):
            if k == "arguments" and isinstance(v, str):
                c = canonical_inner(v, depth + 1)
            else:
                c = canonical(v, depth + 1)
                if c is None:
                    return None
            parts.append(push_string(k.encode("utf-8")) + b":" + c)
        return b"{" + b",".join(parts) + b"}"
    if isinstance(value, list):
        parts = []
        for v in value:
            c = canonical(v, depth + 1)
            if c is None:
                return None
            parts.append(c)
        return b"[" + b",".join(parts) + b"]"
    return {True: b"true", False: b"false", None: b"null"}[value]


def canonical_inner(s: str, depth: int) -> bytes:
    plain = push_string(s.encode("utf-8"))
    if depth > MAX_DEPTH:
        return plain
    try:
        inner = parse(s)
    except (ValueError, RecursionError):
        return plain
    c = canonical(inner, depth + 1)
    return plain if c is None else push_string(c)


def continues(b: int) -> bool:
    return 0x80 <= b < 0xC0


def kept_content(content: bytes, elide: bool, cap: int) -> bytes:
    if elide:
        return b"[tool output elided: %d bytes]" % len(content)
    if len(content) <= cap:
        return content
    half = cap // 2
    head = half
    while 0 < head < len(content) and continues(content[head]):
        head -= 1
    tail = len(content) - half
    while tail < len(content) and continues(content[tail]):
        tail += 1
    head = min(head, tail)
    return content[:head] + b"\n[... %d bytes cut ...]\n" % (tail - head) + content[tail:]


def write_message(msg, elide: bool, cap: int) -> bytes | None:
    if not isinstance(msg, Obj):
        return None
    keys = [k for k, _ in msg]
    if len(set(keys)) != len(keys):
        return None
    role = first(msg, "role")
    tool = isinstance(role, str) and role == "tool"
    parts = []
    for k, v in sorted(msg, key=lambda kv: kv[0].encode("utf-8")):
        if tool and k == "content" and isinstance(v, str):
            c = push_string(kept_content(v.encode("utf-8"), elide, cap))
        else:
            c = canonical(v, 1)
            if c is None:
                return None
        parts.append(push_string(k.encode("utf-8")) + b":" + c)
    return b"{" + b",".join(parts) + b"}"


def unsigned(value) -> int | None:
    if isinstance(value, Num) and value.text.isdigit() and value.text.isascii() and int(value.text) < 2 ** 64:
        return int(value.text)
    return None


def ref_pack(messages, budget: int, low: int, cap: int, cutoff: int):
    """(cutoff, over, packed) or a refusal reason."""
    if not isinstance(messages, list) or isinstance(messages, Obj):
        return 2
    full, short = [], []
    for m in messages:
        f = write_message(m, False, cap)
        s = write_message(m, True, cap)
        if f is None or s is None:
            return 3
        full.append(f)
        short.append(s if len(s) < len(f) else f)
    n = len(full)
    size = 2 + max(0, n - 1) + sum(len(short[k]) if k < cutoff else len(full[k]) for k in range(n))
    c = min(cutoff, n)
    mark = min(low, budget)
    if size > budget:
        while c < n and size > mark:
            size -= len(full[c]) - len(short[c])
            c += 1
    out = b"[" + b",".join(short[j] if j < c else full[j] for j in range(n)) + b"]"
    return c, len(out) > budget, out


def ref_reply(request: bytes) -> bytes:
    try:
        req = parse(request.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        return b"E\x01"
    if not isinstance(req, Obj):
        return b"E\x02"
    nums = [unsigned(first(req, k)) for k in ("budget", "low", "cap", "cutoff")]
    if any(v is None for v in nums):
        return b"E\x02"
    got = ref_pack(first(req, "messages"), *nums)
    if isinstance(got, int):
        return b"E" + bytes([got])
    c, over, out = got
    return b"P" + c.to_bytes(8, "little") + int(over).to_bytes(8, "little") + len(out).to_bytes(8, "little") + out


# ---- sessions ----

TOOLS = ["search", "open_page", "read_file", "run_tests", "get_reservation", "list_flights", "calculate"]
WORDS = ["flight", "seat", "refund", "reservation", "passenger", "baggage", "ok", "Ünïcödé", "键", "😀", "tab\t",
         "quote\"", "back\\slash", "line\nbreak"]


def gen_arguments(r: random.Random) -> list:
    """A tool call's arguments as pairs (spelled freshly on every turn)."""
    pairs = []
    for name in r.sample(["id", "query", "limit", "path", "user_id", "flags", "cabin", "date"], r.randint(1, 4)):
        kind = r.random()
        if kind < 0.4:
            pairs.append((name, r.choice(WORDS) + str(r.randint(0, 999))))
        elif kind < 0.7:
            pairs.append((name, Num(str(r.randint(0, 10 ** 6)))))
        elif kind < 0.85:
            pairs.append((name, [Num(str(r.randint(0, 9))), r.choice(WORDS)]))
        else:
            pairs.append((name, Obj([("x", True), ("y", None)])))
    return pairs


def tool_output(r: random.Random) -> str:
    size = r.choice([30, 120, 400, 900, 900, 2500, 6000, 20000]) + r.randint(0, 99)
    words = []
    while sum(len(w) + 1 for w in words) < size:
        words.append(r.choice(WORDS))
    return " ".join(words)


def spell_value(r: random.Random, value) -> str:
    """Another spelling of a value; an `arguments` string holding JSON is itself re-spelled."""
    if isinstance(value, Num):
        return spell_number(r, value.text)
    if isinstance(value, str):
        return spell_string(r, value)
    if isinstance(value, Obj):
        members = list(value)
        r.shuffle(members)
        inner = []
        for k, v in members:
            text = spell_value(r, v)
            inner.append(spell_string(r, k) + space(r) + ":" + space(r) + text)
        return "{" + space(r) + ("," + space(r)).join(inner) + space(r) + "}"
    if isinstance(value, list):
        return "[" + space(r) + ("," + space(r)).join(spell_value(r, v) for v in value) + space(r) + "]"
    return {True: "true", False: "false", None: "null"}[value]


def message_value(r: random.Random, m: dict):
    """A message as an `Obj`; tool-call arguments become JSON strings, spelled afresh."""
    pairs = []
    for k, v in m.items():
        if k == "tool_calls":
            calls = []
            for call in v:
                args = spell_value(r, Obj(call["args"]))
                calls.append(Obj([("id", call["id"]), ("type", "function"),
                                  ("function", Obj([("name", call["name"]), ("arguments", args)]))]))
            pairs.append((k, calls))
        else:
            pairs.append((k, v))
    return Obj(pairs)


def session(r: random.Random, turns: int) -> list[list[dict]]:
    """The message history after each turn of one agent session."""
    history = [{"role": "system", "content": "You are an airline agent. Follow the policy."},
               {"role": "user", "content": "I want to change my flight " + str(r.randint(1, 999))}]
    states = []
    for t in range(turns):
        calls = []
        for _ in range(r.choice([0, 1, 1, 2, 3])):
            calls.append({"id": "call_%d_%d" % (t, len(calls)), "name": r.choice(TOOLS), "args": gen_arguments(r)})
        assistant = {"role": "assistant", "content": r.choice(["", "Let me check.", "Looking up " + r.choice(WORDS)])}
        if calls:
            assistant["tool_calls"] = calls
        history.append(assistant)
        for call in calls:
            history.append({"role": "tool", "tool_call_id": call["id"], "name": call["name"],
                            "content": tool_output(r)})
        if r.random() < 0.3:
            history.append({"role": "user", "content": "Thanks, and " + r.choice(WORDS)})
        states.append([dict(m) for m in history])
    return states


def request_text(r: random.Random, history: list[dict], budget: int, low: int, cap: int, cutoff: int) -> bytes:
    """The request, members shuffled; its own numbers stay plain digits (the service reads whole numbers only)."""
    messages = "[" + ",".join(spell_value(r, message_value(r, m)) for m in history) + "]"
    members = [('"budget"', str(budget)), ('"low"', str(low)), ('"cap"', str(cap)), ('"cutoff"', str(cutoff)),
               ('"messages"', messages)]
    r.shuffle(members)
    return ("{" + ",".join(space(r) + k + space(r) + ":" + space(r) + v for k, v in members) + "}").encode("utf-8")


def run(binary: str, requests: list[bytes]) -> list[bytes]:
    data = b"".join(len(q).to_bytes(8, "little") + q for q in requests)
    out = subprocess.run([binary], input=data, capture_output=True, timeout=600).stdout
    replies, i = [], 0
    while i < len(out):
        if out[i:i + 1] == b"P":
            n = int.from_bytes(out[i + 17:i + 25], "little")
            replies.append(out[i:i + 25 + n])
            i += 25 + n
        elif out[i:i + 1] == b"E":
            replies.append(out[i:i + 2])
            i += 2
        else:
            replies.append(out[i:])
            break
    return replies


def check(binary: str, seed: int, sessions: int, dump: str = "") -> int:
    r = random.Random(seed)
    requests, expect, meta = [], [], []
    for s in range(sessions):
        budget = r.choice([6000, 12000, 24000, 48000])
        low = budget * r.choice([50, 60, 75]) // 100
        cap = r.choice([1000, 4000, 8000])
        cutoff = 0
        for t, history in enumerate(session(r, r.randint(6, 24))):
            for spelling in range(2):
                q = request_text(r, history, budget, low, cap, cutoff)
                want = ref_reply(q)
                requests.append(q)
                expect.append(want)
                meta.append((s, t, spelling, budget, cutoff))
            if want[:1] == b"P":
                cutoff = int.from_bytes(want[1:9], "little")
    bad_cases = [b"not json", b"[1,2]", b'{"budget":1,"low":1,"cap":1}', b'{"budget":1,"low":1,"cap":1,"cutoff":-1,'
                 b'"messages":[]}', b'{"budget":1,"low":1,"cap":1,"cutoff":0,"messages":{}}',
                 b'{"budget":9,"low":9,"cap":9,"cutoff":0,"messages":[1]}',
                 b'{"budget":9,"low":9,"cap":9,"cutoff":0,"messages":[{"role":"user","role":"tool"}]}',
                 b'{"budget":99,"low":9,"cap":9,"cutoff":0,"messages":[{"role":"tool","content":"' + "é" .encode()
                 * 20 + b'"}]}', b'{"budget":1,"low":1,"cap":1,"cutoff":0,"messages":[]}']
    for q in bad_cases:
        requests.append(q)
        expect.append(ref_reply(q))
        meta.append(("edge", 0, 0, 0, 0))
    if dump:
        Path(dump).write_bytes(b"".join(len(q).to_bytes(8, "little") + q for q in requests))
    got = run(binary, requests)
    problems = 0
    if len(got) != len(expect):
        print(f"REPLY COUNT: {len(got)} of {len(expect)}")
        problems += 1
    by_turn = {}
    stable = moved = 0
    for k, (g, w, m) in enumerate(zip(got, expect, meta)):
        if g != w:
            problems += 1
            if problems <= 10:
                print(f"  differs at request {k} {m[:3]}: binary {g[:40]!r} reference {w[:40]!r}")
            continue
        if m[0] == "edge" or g[:1] != b"P":
            continue
        c = int.from_bytes(g[1:9], "little")
        over = int.from_bytes(g[9:17], "little")
        packed = g[25:]
        if not over and len(packed) > m[3]:
            problems += 1
            print(f"  over the budget without the flag at {m[:3]}")
        if c < m[4]:
            problems += 1
            print(f"  cutoff moved back at {m[:3]}")
        key = (m[0], m[1])
        if m[2] == 1 and by_turn.get(key) is not None and by_turn[key] != (c, packed):
            problems += 1
            print(f"  another spelling packed differently at {m[:3]}")
        if m[2] == 0:
            prev = by_turn.get((m[0], m[1] - 1))
            if prev is not None:
                if prev[0] == c:
                    if not packed.startswith(prev[1][:-1]):
                        problems += 1
                        print(f"  prefix changed while the cutoff stayed at {m[:3]}")
                    stable += 1
                else:
                    moved += 1
            by_turn[key] = (c, packed)
    print(f"{len(requests)} requests in {sessions} sessions (two spellings a turn), {len(bad_cases)} edge cases")
    print(f"turns that kept the previous packed prefix: {stable}; turns that moved the cutoff: {moved}")
    print(f"problems: {problems}")
    return 0 if problems == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("binary")
    c.add_argument("--seed", type=int, default=0)
    c.add_argument("--sessions", type=int, default=40)
    c.add_argument("--dump", default="", help="also write the request stream here (for strace)")
    a = ap.parse_args()
    return check(a.binary, a.seed, a.sessions, a.dump)


if __name__ == "__main__":
    sys.exit(main())
