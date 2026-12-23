"""Send every program random work, and compare its answers with an independent reference in Python.

    python3 scripts/reference_checks.py                     every check that needs only Python
    python3 scripts/reference_checks.py --huggingface       also the tokenizer and the renderer against Hugging Face
    python3 scripts/reference_checks.py --seed 7 packer     another seed, or the programs named

The proofs say what a program can never do. Whether its answers are right is tested, and these are the tests: a reference
written apart from the program answers the same random requests, and the two must agree. The Hugging Face checks need
`pip install transformers jinja2` and `python3 scripts/fetch_race_data.py tokenizer`.
Outputs go to work/reference_checks/. Exit code 0 when every check agrees.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rattle_agents import _run  # noqa: E402

OUT = ROOT / "work" / "reference_checks"
PY = [sys.executable, "-X", "utf8"]
TABLE = str(_run.TABLE)
TOKENIZER = ROOT / "work" / "tokenizer"


def bench(name: str) -> str:
    return str(ROOT / "bench" / name)


def steps(seed: int) -> dict[str, list[list[str]]]:
    """Each program's check, as commands that run one after another. The last one gives the verdict."""
    s, w = str(seed), lambda name: str(OUT / name)
    b = {name: _run.path(name) for name in _run.PROGRAMS}
    cases = str(ROOT / "oracle" / "bash_stub" / "bypass_cases.jsonl")
    shell = [PY + ["-I", bench("shell_checker/mutate.py"), "deep", w("deep.jsonl")],
             PY + ["-I", bench("shell_checker/mutate.py"), "mutants", cases, w("mutants.jsonl"), "--n", "20000", "--seed", s],
             PY + ["-I", bench("shell_checker/compare.py"), b["shell_checker"], cases, w("deep.jsonl"), w("mutants.jsonl")]]
    generated = {"edit_applier": "edit_applier/edits_bench.py", "tool_guard": "tool_guard/guard_bench.py",
                 "stream_calls": "stream_calls/stream_bench.py"}
    talking = {"dispatcher": "dispatcher/dispatch_bench.py", "memo_cache": "memo_cache/memo_bench.py",
               "packer": "packer/pack_bench.py", "request_queue": "request_queue/queue_bench.py",
               "kv_router": "kv_router/router_bench.py", "memory_index": "memory_index/index_bench.py",
               "message_bus": "message_bus/bus_bench.py"}
    checks = {
        "shell_checker": shell,
        "file_server": [PY + ["-I", bench("file_server/fs_bench.py"), "check", b["file_server"] + " {root}", "--ops", "3000",
                              "--seed", s, "--race", "2000"]],
        "html_extractor": [PY + ["-I", bench("html_extractor/extract_bench.py"), "check", b["html_extractor"]]],
        "grammar_masks": [PY + ["-I", bench("grammar_masks/mask_bench.py"), "check", b["grammar_masks"], TABLE, "--seed", s]],
        "budget_gateway": [PY + ["-I", bench("budget_gateway/race_gateway.py"), "race", b["budget_gateway"], "--rounds", "2"]],
    }
    for name, script in generated.items():
        checks[name] = [PY + ["-I", bench(script), "gen", w(name + ".req"), w(name + ".exp"), "--seed", s],
                        PY + ["-I", bench(script), "check", w(name + ".req"), w(name + ".exp"), b[name]]]
    for name, script in talking.items():
        checks[name] = [PY + ["-I", bench(script), "check", b[name], "--seed", s]]
    checks["chat_renderer"] = [PY + ["-I", bench("chat_renderer/render_bench.py"), "check", b["chat_renderer"], TABLE,
                                     str(TOKENIZER), "--seed", s]]
    checks["tokenizer"] = [PY + ["-I", bench("tokenizer/tok_bench.py"), "check", b["tokenizer"], TABLE,
                                 str(TOKENIZER / "tokenizer.json"), "--seed", s]]
    return checks


HUGGING_FACE = ("chat_renderer", "tokenizer")

# Three of the scripts print a verdict and always exit with 0, so their output has to hold these
MUST_SAY = {"shell_checker": [r"^agreement: same \d+$"],
            "file_server": [r"^escapes: (\d+) of \1 held$", r"^operations: (\d+) of \1 agree with the disk$",
                            r"^rename race: \d+ reads, 0 returned the secret$"],
            "budget_gateway": [r'"ours": \{[^}]*"rounds_with_any_budget_over": 0,']}


def run(name: str, commands: list[list[str]]) -> tuple[bool, str, float]:
    start, text, code = time.monotonic(), "", 0
    env = dict(os.environ, HF_HUB_OFFLINE="1", TOKENIZERS_PARALLELISM="false")
    for cmd in commands:
        done = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                              errors="replace", env=env)
        text += done.stdout
        code = done.returncode
        if code:
            break
    (OUT / f"{name}.txt").write_text(text, encoding="utf-8")
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    said = all(re.search(must, text, re.M) for must in MUST_SAY.get(name, ()))
    last = "no budget over its cap in 2 rounds" if name == "budget_gateway" and said else lines[-1] if lines else ""
    return code == 0 and said, last, time.monotonic() - start


def main() -> int:
    ap = argparse.ArgumentParser(description="compare every program with an independent reference")
    ap.add_argument("programs", nargs="*")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--huggingface", action="store_true")
    ap.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    checks = steps(a.seed)
    if unknown := set(a.programs) - set(checks):
        ap.error(f"no check for {', '.join(sorted(unknown))}")
    names = a.programs or [n for n in _run.PROGRAMS if n in checks and (a.huggingface or n not in HUGGING_FACE)]
    bad = []
    with concurrent.futures.ThreadPoolExecutor(a.jobs) as pool:
        waiting = {pool.submit(run, n, checks[n]): n for n in names}
        for done in concurrent.futures.as_completed(waiting):
            name, (good, last, seconds) = waiting[done], done.result()
            print(f"{'agrees' if good else 'DIFFERS':8s} {name:15s} {seconds:5.1f} s  {last[:110]}", flush=True)
            if not good:
                bad.append(name)
    for name in bad:
        print(f"\n---- {name}\n" + (OUT / f"{name}.txt").read_text(encoding="utf-8")[-3000:])
    print(f"\n{len(names) - len(bad)} of {len(names)} programs agree with their reference, seed {a.seed}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
