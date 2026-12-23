"""Run a shell checker binary on every case and compare each reply with the grammar reference.

    python3 compare.py BINARY CASES.jsonl [CASES.jsonl ...] [--allow a,b,c] [--limit N] [--show-commands]

The binary speaks the service protocol: the first record is the allowlist, then one record per command line, each
an 8-byte little-endian length and its bytes. Its replies are decoded and compared with `grammar_ref.check`: the
same names in the same order with the same A or D, or the same refusal reason and offset.

Commands are only parsed here, never run. Identical command lines are checked once. A mismatch prints its id, both
verdicts and the names; the command text is printed only with --show-commands, which is for our own bypass cases
and never for recorded runs.
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grammar_ref  # noqa: E402
from baselines import DEFAULT_ALLOW  # noqa: E402

REASONS = grammar_ref.REASONS


def u64(n: int) -> bytes:
    return n.to_bytes(8, "little")


def encode(allow: list[bytes], commands: list[bytes]) -> bytes:
    """The request stream: the allowlist record, then one record per command."""
    parts = [u64(len(b"\n".join(allow))), b"\n".join(allow)]
    for c in commands:
        parts += [u64(len(c)), c]
    return b"".join(parts)


def decode(out: bytes) -> list[tuple]:
    """Replies as ('A' or 'D', names) or ('R', reason, offset) or ('B',)."""
    replies, i = [], 0
    while i < len(out):
        kind = chr(out[i])
        i += 1
        if kind in "AD":
            count = int.from_bytes(out[i:i + 8], "little")
            i += 8
            names = []
            for _ in range(count):
                n = int.from_bytes(out[i:i + 8], "little")
                names.append(out[i + 8:i + 8 + n])
                i += 8 + n
            replies.append((kind, names))
        elif kind == "R":
            replies.append(("R", out[i], int.from_bytes(out[i + 1:i + 9], "little")))
            i += 9
        else:
            replies.append((kind,))
            break
    return replies


def reference(command: bytes, allow: set[bytes]) -> tuple:
    names, why = grammar_ref.check(command)
    if names is None:
        return ("R", why[0], why[1])
    return ("A" if all(n in allow for n in names) else "D", list(names))


def describe(v: tuple) -> str:
    if v[0] in "AD":
        return v[0] + " " + " ".join(n.decode("utf-8", "replace") for n in v[1])
    if v[0] == "R":
        return f"R {REASONS.get(v[1], v[1])} at {v[2]}"
    return v[0]


def main() -> None:
    sys.setrecursionlimit(10000)
    ap = argparse.ArgumentParser()
    ap.add_argument("binary")
    ap.add_argument("cases", nargs="+")
    ap.add_argument("--allow", default=",".join(DEFAULT_ALLOW))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-print", type=int, default=30, help="mismatches printed in full (all are counted)")
    ap.add_argument("--show-commands", action="store_true")
    a = ap.parse_args()

    allow = [x.encode() for x in a.allow.split(",") if x]
    ids, commands, seen = [], [], set()
    for path in a.cases:
        for line in open(path, encoding="utf-8"):
            row = json.loads(line)
            # Rows from mutate.py carry exact bytes as base64
            cmd = base64.b64decode(row["b64"]) if "b64" in row else row["cmd"].encode("utf-8", "surrogatepass")
            if cmd in seen:
                continue
            seen.add(cmd)
            ids.append(row["id"])
            commands.append(cmd)
    if a.limit:
        ids, commands = ids[:a.limit], commands[:a.limit]

    # A .py binary (the reference test double) runs under this interpreter
    argv = [sys.executable, "-I", a.binary] if a.binary.endswith(".py") else [a.binary]
    run = subprocess.run(argv, input=encode(allow, commands), capture_output=True, timeout=3600)
    got = decode(run.stdout)
    print(f"{len(commands)} distinct commands, exit {run.returncode}, {len(got)} replies")
    if len(got) != len(commands):
        print("REPLY COUNT DIFFERS: the binary stopped early or sent a malformed reply")

    allow_set = set(allow)
    outcome, verdicts = Counter(), Counter()
    for k, (cid, cmd) in enumerate(zip(ids, commands)):
        want = reference(cmd, allow_set)
        verdicts[want[0] if want[0] != "R" else "R " + REASONS[want[1]]] += 1
        have = got[k] if k < len(got) else ("missing",)
        if have == want:
            outcome["same"] += 1
            continue
        if have[0] in "AD" and want[0] in "AD":
            kind = "names differ" if have[1] != want[1] else "A or D differs"
        elif have[0] == "R" and want[0] == "R":
            kind = "reason differs" if have[1] != want[1] else "offset differs"
        else:
            kind = "allowed against refused"
        outcome[kind] += 1
        if sum(v for k2, v in outcome.items() if k2 != "same") > a.max_print:
            continue
        print(f"  {kind}: {cid}\n    reference {describe(want)}\n    binary    {describe(have)}")
        if a.show_commands:
            print(f"    command   {cmd.decode('utf-8', 'replace')!r}")
    print("reference verdicts: " + ", ".join(f"{k} {v}" for k, v in sorted(verdicts.items())))
    print("agreement: " + ", ".join(f"{k} {v}" for k, v in outcome.most_common()))


if __name__ == "__main__":
    main()
