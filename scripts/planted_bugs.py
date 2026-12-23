"""Plant each known bug, and check that Rattle refuses to prove the program.

    python3 scripts/planted_bugs.py                     every service
    python3 scripts/planted_bugs.py budget_gateway      the ones named
    python3 scripts/planted_bugs.py --crates            the shared tokenizer crate, through the tokenizer service

A proof is only worth something if a wrong program fails it. Each service keeps a list of small edits in
variants/variants.json. Most are bugs, such as a gateway that never releases a reservation or a reply written to the
error stream, and each names the place where the proof must break. A few are harmless, and must still prove.

Each edit is made in the service's own files, checked with Rattle's quick `.dev` run, and taken back. A failure there is
enough to show that a claim bites. The service itself gets its verdict from a clean build (scripts/prove.sh).
Run scripts/get_rattle.sh first. Outputs go to work/planted_bugs/. Exit code 0 when every edit behaves as it should.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "work" / "planted_bugs"


def enclosing(text: str, line: int) -> str:
    """The definition that a line of an .antt file belongs to: the nearest line at or above it that starts at the left
    edge with a name (`pub` dropped)."""
    lines = text.split("\n")
    for k in range(min(line, len(lines)) - 1, -1, -1):
        row = lines[k]
        if row and not row[0].isspace() and not row.startswith(("--", "from ", "use ", "mod ", "abbrev ")):
            words = row.split()
            return words[1] if words[0] == "pub" and len(words) > 1 else words[0]
    return "?"


def failing_places(output: str, texts: dict[Path, str]) -> list[str]:
    """The open goals, and the proof definitions that errors point to, from the output of a `.dev` run."""
    places = []
    for row in output.split("\n"):
        row = row.strip()
        if row.startswith("goal "):
            places.append(row[5:].split(",")[0])
        elif row.startswith("error: `") and "` has goals" in row:
            places.append("in " + row[8:].split("`")[0])
        elif row.startswith("--> ") and "/proofs/" in row:
            name, line = row[4:].split(":")[:2]
            path = ROOT / name
            if path not in texts:
                texts[path] = path.read_text(encoding="utf-8")
            places.append("answer " + enclosing(texts[path], int(line)))
    return list(dict.fromkeys(places))


def run(package: str, target: str, edits: list[dict]) -> tuple[int, str, float, dict[Path, str]]:
    """Make the edits, run the check, and put the files back whatever happens."""
    originals: dict[Path, str] = {}
    edited: dict[Path, str] = {}
    env = dict(os.environ, PATH=f"{ROOT / 'work' / 'bin'}{os.pathsep}{os.environ['PATH']}")
    try:
        for edit in edits:
            path = ROOT / package / edit["file"]
            text = path.read_text(encoding="utf-8")
            originals.setdefault(path, text)
            if text.count(edit["old"]) != 1:
                raise SystemExit(f"{path}: the text to edit occurs {text.count(edit['old'])} times")
            edited[path] = text.replace(edit["old"], edit["new"])
            path.write_text(edited[path], encoding="utf-8", newline="\n")
        start = time.time()
        done = subprocess.run(["bazel", "run", f"//{target}.dev"], cwd=ROOT, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        return done.returncode, done.stdout, time.time() - start, edited
    finally:
        for path, text in originals.items():
            path.write_text(text, encoding="utf-8", newline="\n")


def judge(code: int, places: list[str], expect: str, clean: int) -> tuple[bool, str]:
    """Whether an edit behaves as it should, and what happened in words."""
    if not expect:
        if code == 0 or (code == clean and not places):
            return True, "still proves, as it should"
        return False, "FAILS, but it is harmless"
    if code == 0:
        return False, "PROVES, but it is a bug"
    if any(p == expect or (p.startswith("answer ") and p.endswith("-" + expect)) for p in places):
        return True, f"refused at {expect.removeprefix('in ').removeprefix('answer ')}"
    return False, f"fails elsewhere: {', '.join(places[:4]) or 'no place named'}"


def check(name: str, package: str, target: str) -> tuple[int, int]:
    rows = json.loads((ROOT / package / "variants" / "variants.json").read_text(encoding="utf-8"))
    clean, output, seconds, _ = run(package, target, [])
    before = set(failing_places(output, {}))
    if clean != 0:
        print(f"{name}: the program itself does not check (exit {clean})", flush=True)
        (OUT / f"{name}_itself.txt").write_text(output, encoding="utf-8")
        return 0, len(rows)
    good = 0
    print(f"\n{name}: proves as it is ({seconds:.1f} s)", flush=True)
    for k, row in enumerate(rows, 1):
        code, output, seconds, edited = run(package, target, row["edits"])
        (OUT / f"{name}_{k}.txt").write_text(output, encoding="utf-8")
        places = [p for p in failing_places(output, dict(edited)) if p not in before]
        ok, said = judge(code, places, row["expect"], clean)
        good += ok
        print(f"  {'ok ' if ok else 'BAD'} {seconds:5.1f} s  {row['what']}: {said}", flush=True)
    return good, len(rows)


def main() -> int:
    ap = argparse.ArgumentParser(description="plant each known bug and check that the proof breaks")
    ap.add_argument("services", nargs="*")
    ap.add_argument("--crates", action="store_true")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    everything = sorted(p.parent.parent.name for p in (ROOT / "services").glob("*/variants/variants.json"))
    unknown = set(a.services) - set(everything)
    if unknown:
        ap.error(f"no such service: {', '.join(sorted(unknown))}")
    jobs = [(s, f"services/{s}", f"services/{s}:{s}") for s in a.services or ([] if a.crates else everything)]
    if a.crates:
        jobs.append(("bpe", "crates/bpe", "crates/bpe:bpe"))
    good = total = 0
    for name, package, target in jobs:
        g, n = check(name, package, target)
        good, total = good + g, total + n
    print(f"\n{good} of {total} edits behave as they should")
    return 0 if good == total else 1


if __name__ == "__main__":
    sys.exit(main())
