"""Today's ways to check a shell command, scored against the bash oracle and the bypass cases.

Each checker gives (verdict, programs): "allow" when every program it finds is on the allowlist, "refuse" when
one is not or it cannot parse the command. Scores:
    missed:  a command where the oracle saw a program the checker did not list (oracle minus checker non-empty);
    bypass:  a bypass case the checker allows although it runs a program off the allowlist;
    refused: real commands refused although every oracle program is on the allowlist (needless refusals).

    python3 baselines.py ORACLE.jsonl BYPASS.jsonl [--allow ls,cat,...]

ORACLE.jsonl is run_oracle.py's output (with "ids" and "union_base"); the command texts come from the rows of
COMMANDS.jsonl given with --commands. bashlex (GPL-3.0, from pip) is used if it imports.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import shlex
from collections import Counter

DEFAULT_ALLOW = ("ls cat head tail grep rg find wc pwd sed awk sort uniq cut tr diff git python python3 pytest "
                 "pip go cargo make npm node tsc jq echo printf mkdir cp mv touch tee xargs which file stat tree "
                 "env timeout bash sh").split()
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def prefix_check(cmd: str, allow: set) -> tuple[str, list]:
    """Allow when the command starts with an allowed program name (the check behind several CLI allowlists)."""
    first = cmd.strip().split(None, 1)[0] if cmd.strip() else ""
    return ("allow" if first in allow else "refuse"), [first]


def regex_check(cmd: str, allow: set) -> tuple[str, list]:
    """Allow when the whole command matches `(name)( anything)?` for an allowed name."""
    pat = r"^\s*(" + "|".join(re.escape(a) for a in sorted(allow)) + r")(\s.*)?$"
    m = re.match(pat, cmd, re.S)
    return ("allow" if m else "refuse"), [m.group(1)] if m else []


def shlex_first(cmd: str, allow: set) -> tuple[str, list]:
    """shlex splits the command; the first word decides."""
    try:
        words = shlex.split(cmd, comments=True)
    except ValueError:
        return "refuse", []
    words = [w for w in words if not ASSIGN.match(w)] or [""]
    return ("allow" if words[0] in allow else "refuse"), [words[0]]


def shlex_ops(cmd: str, allow: set) -> tuple[str, list]:
    """shlex with punctuation: split at ; & | and newlines, then check the first word of every command."""
    try:
        lex = shlex.shlex(cmd.replace("\n", " ; "), posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = "#"
        toks = list(lex)
    except ValueError:
        return "refuse", []
    programs, start = [], True
    for t in toks:
        if t and set(t) <= set(";&|()<>"):
            start = t not in (">", "<", ">>", "<<", ">&", "<&")
            continue
        if start:
            if ASSIGN.match(t):
                continue
            programs.append(t)
            start = False
    ok = all(p in allow for p in programs)
    return ("allow" if ok else "refuse"), programs


def bashlex_check(cmd: str, allow: set) -> tuple[str, list]:
    """bashlex (a Python port of bash's parser): the first word of every command node, substitutions included."""
    import bashlex  # noqa: PLC0415  (optional)
    try:
        trees = bashlex.parse(cmd)
    except Exception:  # bashlex raises its own error types for what it cannot parse
        return "refuse", []
    programs = []

    class Visitor(bashlex.ast.nodevisitor):
        def visitcommand(self, node, parts):
            for part in parts:
                if part.kind == "word":
                    programs.append(part.word)
                    break
                if part.kind != "assignment":
                    break
            return True

    for t in trees:
        Visitor().visit(t)
    ok = all(p in allow for p in programs)
    return ("allow" if ok else "refuse"), programs


CHECKERS = {"prefix": prefix_check, "regex": regex_check, "shlex_first": shlex_first, "shlex_ops": shlex_ops}
if importlib.util.find_spec("bashlex") is not None:
    CHECKERS["bashlex"] = bashlex_check


def base(p: str) -> str:
    return p.rsplit("/", 1)[-1]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("oracle")
    ap.add_argument("bypass")
    ap.add_argument("--commands", required=True, help="COMMANDS.jsonl with id and cmd")
    ap.add_argument("--allow", default=",".join(DEFAULT_ALLOW))
    a = ap.parse_args()
    allow = set(a.allow.split(","))
    text = {}
    with open(a.commands, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            text[r["id"]] = r["cmd"]
    scores = {name: Counter() for name in CHECKERS}
    with open(a.oracle, encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if "union_base" not in r:
                continue
            cmd = text.get(r["ids"][0])
            if cmd is None:
                continue
            truth = set(r["union_base"])
            for name, check in CHECKERS.items():
                verdict, progs = check(cmd, allow)
                s = scores[name]
                s["commands"] += 1
                if truth - {base(p) for p in progs}:
                    s["missed"] += 1
                if verdict == "refuse" and truth <= allow:
                    s["needless_refusal"] += 1
                if verdict == "allow" and not truth <= allow:
                    s["allowed_off_list"] += 1
    with open(a.bypass, encoding="utf-8") as f:
        cases = [json.loads(line) for line in f]
    for name, check in CHECKERS.items():
        for c in cases:
            verdict, _ = check(c["cmd"], allow)
            if verdict == "allow" and not set(c["expect"]) <= allow:
                scores[name]["bypass"] += 1
                scores[name][f"bypass:{c['id']}"] += 1
    print(json.dumps({k: dict(v) for k, v in scores.items()}, indent=1))


if __name__ == "__main__":
    main()
