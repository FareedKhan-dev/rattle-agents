"""The result cache: behaviour check against an independent Python reference.

    python3 memo_bench.py check BINARY [--seed N] [--calls N]

The reference (`canon`, `compact`) is written from the service's stated rules, not from its code:
- a call's key is its canonical JSON: object members sorted by their keys' UTF-8 bytes, strings written as
  `json.dumps(s, ensure_ascii=False)` writes them, numbers as exact decimals in one spelling (significant digits
  without leading or trailing zeros, then `e` and the power of ten when it is not 0; zero is `0`), no whitespace;
  a repeated object key, or an exponent of more than 15 digits, makes a call that cannot be cached;
- a stored result comes back compact: strings re-escaped the same way, numbers and literals as written, members
  in their order.

What is checked, on the service started as `BINARY PORT WORKERS MAX_BYTES`:
1. every call, re-spelled many ways (member order, spacing, escapes, number forms), hits its stored result, and
   the result is the reference's compact form of what was stored;
2. a call whose reference key differs from every stored key misses (no wrong hit);
3. a second put of the same call answers `X` and keeps the first result;
4. repeated keys, bad JSON and unknown commands answer `?`;
5. `N` counts entries and bytes as the reference does, and a cap answers `F` once it is reached;
6. eight client threads at once get the same answers.
Exit code 0 when every check holds.
"""
from __future__ import annotations

import argparse
import json
import random
import socket
import subprocess
import sys
import threading
import time

# ---- the reference ----


class Num:
    """A number kept as the text it was written with."""

    def __init__(self, text: str):
        self.text = text


def _no_dupes(pairs):
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("repeated key")
    return pairs  # a list of pairs keeps the order and the members


def parse(text: str):
    """The value of a JSON text, numbers as `Num`, objects as lists of pairs; raises for what is refused."""
    def no_constant(name):
        raise ValueError(name)
    return json.loads(text, parse_int=Num, parse_float=Num, parse_constant=no_constant,
                      object_pairs_hook=_no_dupes)


def parse_keep_dupes(text: str):
    """Like `parse`, but repeated keys are kept (a stored result may hold them)."""
    def no_constant(name):
        raise ValueError(name)
    return json.loads(text, parse_int=Num, parse_float=Num, parse_constant=no_constant,
                      object_pairs_hook=lambda pairs: pairs)


def exact(text: str) -> str | None:
    """A number's canonical text, or None when its exponent has more than 15 digits."""
    negative = text.startswith("-")
    body = text[1:] if negative else text
    mantissa, _, exp_text = body.replace("E", "e").partition("e")
    whole, _, frac = mantissa.partition(".")
    exponent = 0
    if exp_text:
        sign = -1 if exp_text.startswith("-") else 1
        digits = exp_text.lstrip("+-")
        if len(digits) > 15:
            return None
        exponent = sign * int(digits)
    digits = (whole + frac).lstrip("0")
    power = exponent - len(frac)
    stripped = digits.rstrip("0")
    power += len(digits) - len(stripped)
    if not stripped:
        return "0"
    out = ("-" if negative else "") + stripped
    if power != 0:
        out += "e" + str(power)
    return out


def canon(value) -> str | None:
    if isinstance(value, Num):
        return exact(value.text)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list) and (not value or not isinstance(value[0], tuple)):
        parts = [canon(v) for v in value]
        return None if any(p is None for p in parts) else "[" + ",".join(parts) + "]"
    if isinstance(value, list):  # an object: a list of (key, value) pairs
        members = sorted(value, key=lambda kv: kv[0].encode("utf-8"))
        parts = []
        for key, v in members:
            c = canon(v)
            if c is None:
                return None
            parts.append(json.dumps(key, ensure_ascii=False) + ":" + c)
        return "{" + ",".join(parts) + "}"
    if value is True:
        return "true"
    if value is False:
        return "false"
    return "null"


def compact(value) -> str:
    if isinstance(value, Num):
        return value.text
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list) and (not value or not isinstance(value[0], tuple)):
        return "[" + ",".join(compact(v) for v in value) + "]"
    if isinstance(value, list):
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + compact(v) for k, v in value) + "}"
    return {True: "true", False: "false", None: "null"}[value]


# ---- generating calls and their spellings ----

WORDS = ["path", "query", "limit", "offset", "url", "name", "arguments", "pattern", "lines", "recursive",
         "a", "b", "é", "ключ", "键", "😀", "", "x y", "tab\tkey", "quote\"d", "back\\slash"]


def gen_number(r: random.Random) -> str:
    """A canonical number: its significant digits and power, as the reference writes it."""
    if r.random() < 0.1:
        return "0"
    digits = str(r.randint(1, 10 ** r.randint(1, 12)))
    digits = digits.rstrip("0") or "1"
    power = r.randint(-12, 12)
    out = ("-" if r.random() < 0.3 else "") + digits
    return out + ("e" + str(power) if power else "")


def gen_value(r: random.Random, depth: int):
    """A value in reference form (numbers as canonical `Num`, objects as pair lists without repeats)."""
    kind = r.random()
    if depth > 3 or kind < 0.3:
        pick = r.random()
        if pick < 0.4:
            return r.choice(WORDS) + str(r.randint(0, 9))
        if pick < 0.8:
            return Num(gen_number(r))
        return r.choice([True, False, None])
    if kind < 0.55:
        return [gen_value(r, depth + 1) for _ in range(r.randint(0, 4))]
    keys = r.sample(WORDS, r.randint(0, 5))
    return [(k, gen_value(r, depth + 1)) for k in keys]


def spell_number(r: random.Random, text: str) -> str:
    """Another spelling of a canonical number: a moved point, added zeros, `e` or `E`, signs."""
    if text in ("0", "-0"):
        return r.choice(["0", "-0", "0.0", "0e5", "-0.000E-3", "0.00"])
    negative = text.startswith("-")
    body = text.lstrip("-")
    digits, _, power_text = body.partition("e")
    power = int(power_text) if power_text else 0
    zeros = r.randint(0, 2)
    m = digits + "0" * zeros
    shown = r.randint(0, 4)
    if len(m) <= shown:
        m = "0" * (shown + 1 - len(m)) + m
    whole, frac = (m[:-shown], m[-shown:]) if shown else (m, "")
    whole = whole.lstrip("0") or "0"
    exponent = power - zeros + shown
    out = ("-" if negative else "") + whole + ("." + frac if frac else "")
    if exponent != 0 or r.random() < 0.3:
        sign = "-" if exponent < 0 else r.choice(["", "+"])
        out += r.choice(["e", "E"]) + sign + str(abs(exponent))
    return out


def spell_string(r: random.Random, s: str) -> str:
    """Another spelling of a string: some characters as \\u escapes (pairs above U+FFFF), `/` as `\\/`."""
    out = ['"']
    for ch in s:
        code = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif code < 0x20 or r.random() < 0.25:
            if code > 0xFFFF:
                v = code - 0x10000
                hi, lo = 0xD800 + (v >> 10), 0xDC00 + (v & 0x3FF)
                out.append("\\u%04x\\u%04X" % (hi, lo) if r.random() < 0.5 else "\\u%04X\\u%04x" % (hi, lo))
            else:
                out.append(("\\u%04x" if r.random() < 0.5 else "\\u%04X") % code)
        elif ch == "/" and r.random() < 0.5:
            out.append("\\/")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def space(r: random.Random) -> str:
    return r.choice(["", "", "", " ", "  ", "\t", " \t "])


def spell(r: random.Random, value) -> str:
    """Another spelling of a value: members shuffled, spacing added, strings and numbers re-spelled."""
    if isinstance(value, Num):
        return spell_number(r, value.text)
    if isinstance(value, str):
        return spell_string(r, value)
    if isinstance(value, list) and (not value or not isinstance(value[0], tuple)):
        return "[" + space(r) + ("," + space(r)).join(spell(r, v) for v in value) + space(r) + "]"
    if isinstance(value, list):
        members = list(value)
        r.shuffle(members)
        inner = ("," + space(r)).join(spell_string(r, k) + space(r) + ":" + space(r) + spell(r, v)
                                      for k, v in members)
        return "{" + space(r) + inner + space(r) + "}"
    return {True: "true", False: "false", None: "null"}[value]


# ---- talking to the service ----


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


def start(binary: str, port: int, workers: int, max_bytes: int) -> subprocess.Popen:
    proc = subprocess.Popen([binary, str(port), str(workers), str(max_bytes)])
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("the service did not start")


def check(binary: str, seed: int, calls: int) -> int:
    r = random.Random(seed)
    problems: list[str] = []
    port = 7400 + seed % 500
    proc = start(binary, port, 4, 10 ** 12)
    try:
        c = Client(port)
        stored: dict[str, str] = {}      # reference key -> reference compact result
        entries_bytes = 0
        call_values = []
        for i in range(calls):
            call = [("name", r.choice(["search", "read", "list", "grep"])), ("arguments", gen_value(r, 1))]
            result = gen_value(r, 2)
            key = canon(call)
            if key is None:
                continue
            result_text = spell(r, result)
            body = "[" + spell(r, call) + "," + space(r) + result_text + "]"
            answer = c.ask("P " + body)
            want = "X" if key in stored else "S"
            if answer != want:
                problems.append(f"put {i}: {answer!r}, wanted {want!r}")
            if want == "S":
                stored[key] = compact(parse_keep_dupes(result_text))
                entries_bytes += len(key.encode("utf-8")) + len(stored[key].encode("utf-8"))
            call_values.append(call)
        hits = misses = 0
        for call in call_values:
            for _ in range(4):
                text = spell(r, call)
                key = canon(parse(text))
                answer = c.ask("G " + text)
                if answer != "H " + stored[key]:
                    problems.append(f"get: {answer[:80]!r}, wanted the stored result for {key[:60]}")
                hits += 1
        # Calls never stored: a near variant of a stored call (one argument changed) and fresh calls
        for call in call_values[: calls // 2]:
            other = [("name", call[0][1]), ("arguments", gen_value(r, 1))]
            key = canon(other)
            if key is None:
                continue
            answer = c.ask("G " + spell(r, other))
            want = ("H " + stored[key]) if key in stored else "M"
            if answer != want:
                problems.append(f"near miss: {answer[:80]!r}, wanted {want[:40]!r}")
            misses += 1
        for line in ['G {"a":1,"a":2}', "P [1]", "P [1,2,3]", "G {", "G 1e1234567890123456", "Q x", "", "G"]:
            answer = c.ask(line)
            if answer != "?":
                problems.append(f"{line!r}: {answer!r}, wanted '?'")
        answer = c.ask("N")
        want = f"N {len(stored)} {entries_bytes}"
        if answer != want:
            problems.append(f"N: {answer!r}, wanted {want!r}")
        c.close()

        # Eight clients at once, each repeating gets of stored calls
        def worker(k: int, out: list):
            rr = random.Random(seed * 100 + k)
            cc = Client(port)
            for call in rr.sample(call_values, min(50, len(call_values))):
                text = spell(rr, call)
                if cc.ask("G " + text) != "H " + stored[canon(parse(text))]:
                    out.append(f"thread {k}: wrong answer")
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

    # The cap: a store of 200 bytes takes entries until the next one would pass it
    proc = start(binary, port + 1, 1, 200)
    try:
        c = Client(port + 1)
        used = 0
        for i in range(40):
            key = f'{{"name":"t","arguments":{{"i":{i}}}}}'
            value = '"' + "v" * 20 + '"'
            answer = c.ask(f"P [{key},{value}]")
            size = len(key) + len(value)
            want = "S" if used + size <= 200 else "F"
            if want == "S":
                used += size
            if answer != want:
                problems.append(f"cap put {i}: {answer!r}, wanted {want!r}")
        c.close()
    finally:
        proc.kill()
        proc.wait()

    print(f"seed {seed}: {len(stored)} stored, {hits} gets of re-spelled calls, {misses} near misses, "
          f"8 threads; problems {len(problems)}")
    for p in problems[:20]:
        print("  ", p)
    return 0 if not problems else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["check"])
    ap.add_argument("binary")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--calls", type=int, default=600)
    a = ap.parse_args()
    return check(a.binary, a.seed, a.calls)


if __name__ == "__main__":
    sys.exit(main())
