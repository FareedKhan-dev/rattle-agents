"""Race of the edit applier against the two usual ways to apply an edit (predictions/predictions_d3.md, P13).

    python3 race_edits.py BINARY [--seed 3] [--n 20000] [--out FILE]

    first_match     `if old in text: text.replace(old, new, 1)`
    count_replace   the same, but refusing when `text.count(old)` is not 1 (the uniqueness rule most edit tools state)
    ours            the edit applier service
Every arm gets the same 20,000 generated edits (`edits_bench.py`), quotes that fit once, never, twice, or in places
that overlap. An edit made while its quote fits two or more places is counted: nobody can say which place was meant.
Every answer of ours must also equal the contract's reference, byte for byte.
A second count shows how common overlaps are in ordinary code: 200,000 random quotes of 1 to 80 bytes from the Python
standard library's files, and how many fit two places while `count` says one.
Also the time each arm needs for the 20,000 edits.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import sysconfig
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from edits_bench import expected, one_case, places, run  # noqa: E402


def split(request: bytes) -> tuple[bytes, bytes, bytes]:
    a, b, c = (int.from_bytes(request[i:i + 8], "little") for i in (0, 8, 16))
    return request[24:24 + a], request[24 + a:24 + a + b], request[24 + a + b:24 + a + b + c]


def first_match(text: bytes, old: bytes, new: bytes) -> bytes | None:
    return text.replace(old, new, 1) if old in text else None


def count_replace(text: bytes, old: bytes, new: bytes) -> bytes | None:
    return text.replace(old, new, 1) if text.count(old) == 1 else None


def replies(stream: bytes) -> list[tuple[str, bytes]]:
    out, i = [], 0
    while i < len(stream):
        tag = chr(stream[i])
        if tag == "A":
            n = int.from_bytes(stream[i + 1:i + 9], "little")
            out.append((tag, stream[i + 9:i + 9 + n]))
            i += 9 + n
        else:
            out.append((tag, b""))
            i += 1
    return out


def overlaps_in_real_code(r: random.Random, n: int) -> dict:
    root = Path(sysconfig.get_paths()["stdlib"])
    texts = [t for t in (p.read_bytes() for p in sorted(root.glob("*.py"))) if len(t) > 2000]
    fit_two = missed = 0
    for _ in range(n):
        text = r.choice(texts)
        size = r.randint(1, 80)
        at = r.randrange(len(text) - size)
        old = text[at:at + size]
        if len(places(text, old)) > 1:
            fit_two += 1
            missed += text.count(old) == 1
    return {"files": len(texts), "quotes": n, "fit_two_or_more_places": fit_two, "of_those_count_says_one": missed}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("binary")
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--n", type=int, default=20000)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    r = random.Random(a.seed)
    cases = [one_case(r) for _ in range(a.n)]
    stream = b"".join(req for _, req in cases)
    want = expected(stream)
    got, code, _ = run(a.binary, stream)
    mine = replies(got)
    edits = [split(req) for _, req in cases]
    fits = [len(places(text, old)) for text, old, _ in edits]
    counts = {name: {"edited_where_the_quote_fits_two_or_more": 0, "edited_where_it_fits_once": 0,
                     "refused_where_it_fits_once": 0} for name in ("first_match", "count_replace", "ours")}
    by_kind: dict[str, int] = {}
    for k, ((text, old, new), n) in enumerate(zip(edits, fits)):
        outs = {"first_match": first_match(text, old, new), "count_replace": count_replace(text, old, new),
                "ours": mine[k][1] if mine[k][0] == "A" else None}
        for name, out in outs.items():
            if n > 1:
                counts[name]["edited_where_the_quote_fits_two_or_more"] += out is not None
                if name == "count_replace" and out is not None:
                    by_kind[cases[k][0]] = by_kind.get(cases[k][0], 0) + 1
            elif n == 1:
                counts[name]["edited_where_it_fits_once" if out is not None else "refused_where_it_fits_once"] += 1
    times = {}
    for name, fn in (("first_match", first_match), ("count_replace", count_replace)):
        runs = []
        for _ in range(5):
            t0 = time.perf_counter()
            for text, old, new in edits:
                fn(text, old, new)
            runs.append(time.perf_counter() - t0)
        times[name + "_in_process"] = round(sorted(runs)[2], 4)
    times["ours_with_its_process_and_pipes"] = round(sorted(run(a.binary, stream)[2] for _ in range(5))[2], 4)
    result = {"seed": a.seed, "edits": a.n, "stream_bytes": len(stream),
              "quote_fits": {"never": fits.count(0), "once": fits.count(1), "two_or_more": sum(n > 1 for n in fits)},
              "ours_equals_the_contract": got == want and code == 0, "arms": counts,
              "count_replace_edits_on_two_places_by_kind": by_kind, "seconds_for_all_edits": times,
              "real_code": overlaps_in_real_code(r, 200_000)}
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
