"""Inputs for the shell checker's differential test: deep nesting from our own templates, and mutated commands.

    python3 mutate.py deep OUT.jsonl
    python3 mutate.py mutants CASES.jsonl [CASES.jsonl ...] OUT.jsonl [--n 50000] [--seed 0]

`deep` writes our own commands nested 1 to 40 levels deep in every construct that raises the grammar's depth, so
the depth limit (32) and the offset of the refusal it gives are tested. `mutants` takes command lines and changes
1 to 3 places each: a metacharacter put in or swapped in, a span deleted or doubled, the whole line wrapped in a
construct, or the line cut short. Rows hold the exact bytes as base64 ("b64"), which compare.py reads. Mutants of
recorded runs are inputs only, and compare.py never prints their text.
Nothing here runs a command.
"""
from __future__ import annotations

import argparse
import base64
import json
import random

BYTES = [b"$", b"`", b"'", b'"', b"\\", b";", b"&", b"|", b"<", b">", b"(", b")", b"{", b"}", b"[", b"]", b"#",
         b"\n", b" ", b"\t", b"*", b"=", b"!", b"~", b"a", b"x", b"0", b"-", b"\x00", b"\xff"]
TOKENS = [b"$(", b")", b"`", b"'", b'"', b"\\", b";", b"&&", b"||", b"|", b"&", b">", b"<", b"<<EOF\n", b"\nEOF\n",
          b"<<-EOF\n", b"<<'EOF'\n", b"<<<", b"{", b"}", b"(", b"((", b"))", b"[[", b"]]", b"if ", b" then ",
          b" fi", b" else ", b"for x in a b; do ", b" done", b"while true; do ", b"case x in a) ", b";;",
          b" esac", b"${", b"$((", b"#", b"\n", b"bash -c '", b'sh -c "', b"eval ", b"env -S ", b"sudo -s ",
          b"xargs ", b"find . -exec ", b" \\;", b" +", b"!", b"function f { ", b"f() { ", b"$", b"$x", b"${x}",
          b"*", b"?", b"[", b"]", b"=", b"x=1 ", b"2>&1", b">(", b"<(", b"\t", b" ", b"--", b"-c", b"time ",
          b"coproc ", b"select x in a; do ", b"!(", b"@(", b"~"]
WRAPS = [(b"$(", b")"), (b"`", b"`"), (b"( ", b" )"), (b"{ ", b"; }"), (b'echo "', b'"'), (b"bash -c '", b"'"),
         (b"if ", b"; then ls; fi"), (b"for i in 1; do ", b"; done"), (b"x=$(", b")"), (b"cat <<EOF\n", b"\nEOF"),
         (b"bash <<EOF\n", b"\nEOF"), (b"$((", b"))"), (b"[[ ", b" ]]"), (b"f() { ", b"; }; f"), (b"time ", b""),
         (b"! ", b""), (b"xargs ", b""), (b"env ", b""), (b"sudo ", b""), (b"timeout 5 ", b""),
         (b"find . -exec ", b" {} +")]


def row(cid: str, cmd: bytes) -> str:
    return json.dumps({"id": cid, "b64": base64.b64encode(cmd).decode()})


def backquotes(inner: bytes, k: int) -> bytes:
    """`inner` inside k levels of backquotes, each level escaping the one inside it."""
    s = inner
    for _ in range(k):
        s = b"`" + s.replace(b"\\", b"\\\\").replace(b"`", b"\\`") + b"`"
    return b"echo " + s


def deep_cases():
    shapes = {
        "subst": (b"$(", b"ls", b")"),
        "subshell": (b"( ", b"ls", b" )"),
        "group": (b"{ ", b"ls", b"; }"),
        "quoted-subst": (b'"$(', b"ls", b')"'),
        "if": (b"if true; then ", b"ls", b"; fi"),
        "for": (b"for x in a; do ", b"ls", b"; done"),
        "while": (b"while false; do ", b"ls", b"; done"),
        "case": (b"case x in x) ", b"ls", b";; esac"),
        "function": (b"f() { ", b"ls", b"; }"),
        "arith": (b"$((", b"1", b"))"),
        "param": (b"${x:-", b"y", b"}"),
        "procsub": (b"cat <(", b"ls", b")"),
        "heredoc-shell": (b"bash <<EOF\n", b"ls\n", b"EOF\n"),
    }
    for name, (pre, mid, post) in shapes.items():
        for k in range(1, 41):
            yield f"deep/{name}/{k}", pre * k + mid + post * k
    for k in range(1, 9):
        yield f"deep/backquote/{k}", backquotes(b"ls", k)
    for k in range(1, 6):
        s = b"ls"
        for _ in range(k):
            s = b"bash -c " + b"'" + s.replace(b"'", b"'\\''") + b"'"
        yield f"deep/bash-c/{k}", s


def mutate(rng: random.Random, c: bytes) -> bytes:
    for _ in range(rng.randint(1, 3)):
        r = rng.random()
        if r < 0.3 and c:
            i = rng.randrange(len(c))
            c = c[:i] + rng.choice(BYTES) + c[i + 1:]
        elif r < 0.6:
            i = rng.randint(0, len(c))
            c = c[:i] + rng.choice(TOKENS) + c[i:]
        elif r < 0.7 and c:
            i = rng.randrange(len(c))
            c = c[:i] + c[min(len(c), i + rng.randint(1, 8)):]
        elif r < 0.8 and c:
            i = rng.randrange(len(c))
            j = min(len(c), i + rng.randint(1, 16))
            c = c[:j] + c[i:j] + c[j:]
        elif r < 0.9:
            pre, post = rng.choice(WRAPS)
            c = pre + c + post
        elif c:
            c = c[:rng.randrange(len(c))]
    return c


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("deep")
    d.add_argument("out")
    m = sub.add_parser("mutants")
    m.add_argument("paths", nargs="+", help="CASES.jsonl ... OUT.jsonl")
    m.add_argument("--n", type=int, default=50000)
    m.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()

    if a.cmd == "deep":
        cases = list(deep_cases())
        with open(a.out, "w", encoding="utf-8") as f:
            f.write("".join(row(cid, cmd) + "\n" for cid, cmd in cases))
        print(f"{len(cases)} nested commands")
        return

    *sources, out = a.paths
    seeds, seen = [], set()
    for path in sources:
        for line in open(path, encoding="utf-8"):
            cmd = json.loads(line)["cmd"].encode("utf-8", "surrogatepass")
            if cmd not in seen:
                seen.add(cmd)
                seeds.append(cmd)
    rng = random.Random(a.seed)
    with open(out, "w", encoding="utf-8") as f:
        for k in range(a.n):
            f.write(row(f"mut/{a.seed}/{k}", mutate(rng, rng.choice(seeds))) + "\n")
    print(f"{a.n} mutants of {len(seeds)} distinct commands")


if __name__ == "__main__":
    main()
