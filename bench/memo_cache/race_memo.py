"""Race of the result cache against the usual cache keys (predictions/predictions_d3.md, P10).

    python3 race_memo.py BINARY [--seed 3] [--calls 500] [--node node] [--out FILE]

Three ways to key a cached tool result by its call:
    ours        the cache service (its canonical key)
    python      a dict keyed by `json.dumps(json.loads(call), sort_keys=True)`
    javascript  a map keyed by the same idea in JavaScript (`stable_key.js`), the language many harnesses run in
Part 1, the same call written another way: 500 generated calls are stored once, then asked for again with one thing
changed at a time (member order, spacing, string escapes, or how a number is written), 500 questions each. Every one
should hit.
Part 2, another call that looks alike: a changed argument, ids past 2^53 that differ in the last digit, and decimals
that differ past the 17th digit, 500 pairs each. None should hit the other call's result.
Also the time one lookup takes: ours over its TCP connection, Python's in process.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from memo_bench import Client, spell_string, start  # noqa: E402

NAMES = ["search", "read_file", "list_files", "grep", "get_order", "convert"]
KEYS = ["path", "query", "limit", "offset", "user_id", "recursive", "lines", "threshold", "tags", "options"]
TEXTS = ["src/main.py", "how to parse json", "café menu", "a/b", "error: \"timeout\"", "naïve", "2026-12-22", "TODO"]


def value(r: random.Random, depth: int = 0):
    k = r.random()
    if k < 0.35:
        return r.choice(TEXTS) + r.choice(["", " " + str(r.randint(0, 99))])
    if k < 0.6:
        return r.randint(0, 5000)
    if k < 0.75:
        return r.randint(1, 999) / r.choice([10, 100])
    if k < 0.85 or depth > 1:
        return r.choice([True, False, None])
    if k < 0.93:
        return [value(r, depth + 1) for _ in range(r.randint(1, 3))]
    return {x: value(r, depth + 1) for x in r.sample(KEYS, r.randint(1, 3))}


def new_call(r: random.Random) -> dict:
    args = {x: value(r) for x in r.sample(KEYS, r.randint(2, 5))}
    args["limit"] = r.randint(1, 5000)               # every call has a number and a string to re-spell
    args["query"] = r.choice(TEXTS) + " " + str(r.randint(0, 10 ** 6))
    return {"name": r.choice(NAMES), "arguments": args}


def write(v, r: random.Random, kind: str) -> str:
    """`v` as JSON text with one kind of thing written another way; "plain" is `json.dumps`' own text."""
    if isinstance(v, bool) or v is None:
        return json.dumps(v)
    if isinstance(v, (int, float)):
        if kind != "numbers":
            return json.dumps(v)
        if isinstance(v, int):
            return r.choice([f"{v}.0", f"{v}e0", f"{v * 10}e-1"])
        return r.choice([json.dumps(v) + "0", f"{round(v * 100)}e-2"])
    if isinstance(v, str):
        return spell_string(r, v) if kind == "escapes" else json.dumps(v, ensure_ascii=False)
    gap = (lambda: r.choice(["", " ", "  "])) if kind == "spacing" else (lambda: "")
    after = "" if kind == "spacing" else " "
    if isinstance(v, list):
        return "[" + gap() + ("," + after).join(gap() + write(x, r, kind) for x in v) + gap() + "]"
    items = list(v.items())
    if kind == "order":
        r.shuffle(items)
    return "{" + gap() + ("," + after).join(
        gap() + (spell_string(r, k) if kind == "escapes" else json.dumps(k, ensure_ascii=False)) + gap() + ":" + after
        + gap() + write(x, r, kind) for k, x in items) + gap() + "}"


def look_alikes(r: random.Random, n: int) -> dict[str, list[tuple[str, str]]]:
    """Pairs of different calls, as text (big ids and long decimals cannot go through Python's floats)."""
    changed, ids, decimals = [], [], []
    for i in range(n):
        c = new_call(r)
        d = {"name": c["name"], "arguments": {**c["arguments"], "limit": c["arguments"]["limit"] + 1}}
        changed.append((json.dumps(c, ensure_ascii=False), json.dumps(d, ensure_ascii=False)))
        base = r.randint(2 ** 59, 2 ** 60) // 1000 * 1000     # the size of ids in use today, such as snowflake ids
        text = '{"name": "get_order", "arguments": {"user_id": %d, "case": %d}}'
        ids.append((text % (base + 2, i), text % (base + 3, i)))
        digits = "".join(r.choice("123456789") for _ in range(20))
        text = '{"name": "convert", "arguments": {"threshold": 0.%s%s, "case": %d}}'
        decimals.append((text % (digits, "1", i), text % (digits, "2", i)))
    return {"changed_argument": changed, "ids_past_2_53": ids, "decimals_past_17_digits": decimals}


def js_keys(node: str, texts: list[str]) -> list[str]:
    done = subprocess.run([node, str(HERE / "stable_key.js")], input=("\n".join(texts) + "\n").encode(),
                          capture_output=True, check=True)
    return done.stdout.decode().split("\n")[:-1]


def py_key(text: str) -> str:
    return json.dumps(json.loads(text), sort_keys=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("binary")
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--calls", type=int, default=500)
    ap.add_argument("--node", default="node")
    ap.add_argument("--port", type=int, default=7460)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    r = random.Random(a.seed)
    calls = [new_call(r) for _ in range(a.calls)]
    plain = [write(c, r, "plain") for c in calls]
    if len({py_key(p) for p in plain}) != len(plain):
        raise SystemExit("the generated calls are not all different")
    result: dict = {"seed": a.seed, "calls": a.calls, "same_call": {}, "another_call": {}}
    proc = start(a.binary, a.port, 2, 10 ** 9)
    try:
        c = Client(a.port)
        for i, p in enumerate(plain):
            if c.ask(f"P [{p}, {i}]") != "S":
                raise RuntimeError("the cache refused a call")
        store = {py_key(p): i for i, p in enumerate(plain)}
        js_store = {k: i for i, k in enumerate(js_keys(a.node, plain))}
        ours_us, py_us = [], []
        for kind in ("order", "spacing", "escapes", "numbers"):
            texts = [write(x, r, kind) for x in calls]
            if any(json.loads(t) != x for t, x in zip(texts, calls)):
                raise SystemExit(f"{kind}: a spelling changed the call")
            hits = {"ours": 0, "python": 0, "javascript": 0}
            for i, t in enumerate(texts):
                t0 = time.perf_counter()
                reply = c.ask("G " + t)
                ours_us.append((time.perf_counter() - t0) * 1e6)
                hits["ours"] += reply == f"H {i}"
                t0 = time.perf_counter()
                got = store.get(py_key(t))
                py_us.append((time.perf_counter() - t0) * 1e6)
                hits["python"] += got == i
            hits["javascript"] = sum(js_store.get(k) == i for i, k in enumerate(js_keys(a.node, texts)))
            result["same_call"][kind] = {"asked": len(texts), "hits": hits}
        for kind, pairs in look_alikes(r, a.calls).items():
            wrong = {"ours": 0, "python": 0, "javascript": 0}
            for k, (one, other) in enumerate(pairs):
                if c.ask(f'P [{one}, "{kind}-{k}"]') not in ("S", "X"):
                    raise RuntimeError("the cache refused a call")
                wrong["ours"] += c.ask("G " + other) == f'H "{kind}-{k}"'
                wrong["python"] += py_key(one) == py_key(other)
            ones, others = js_keys(a.node, [x for x, _ in pairs]), js_keys(a.node, [x for _, x in pairs])
            wrong["javascript"] = sum(x == y for x, y in zip(ones, others))
            result["another_call"][kind] = {"pairs": len(pairs), "wrong_hits": wrong}
        c.close()
    finally:
        proc.kill()
        proc.wait()
    result["lookup_us_median"] = {"ours_over_tcp": round(statistics.median(ours_us), 1),
                                  "python_in_process": round(statistics.median(py_us), 1)}
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
