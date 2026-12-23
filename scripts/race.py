"""Run the races again: each part against the tools that it was raced with.

    python3 scripts/race.py list                      the races and what each one needs
    python3 scripts/race.py setup packer kv_router    get what these races need, into work/ (no names: all of them)
    python3 scripts/race.py run packer kv_router      run them (no names: all of them)
    python3 scripts/race.py run --quick packer        a short run, to see that a race works

The rivals come at the versions that were raced, which are in race_requirements.txt and below. Results go to work/races/,
in the same files as results/races/. A few races need Ubuntu packages, and `setup` asks sudo for them.
Times depend on the machine, so compare the ratios. Counts such as lost messages or torn saves should come out alike.
"""
from __future__ import annotations

import argparse
import functools
import os
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rattle_agents import _run  # noqa: E402

WORK, OUT = ROOT / "work", ROOT / "work" / "races"
PY = WORK / "venv" / "bin" / "python"
LITELLM = WORK / "venv-litellm" / "bin" / "python"
NODE = WORK / "node" / "bin" / "node"
SERVERS = WORK / "reference_file_servers"
ENTRY = "node_modules/@modelcontextprotocol/server-filesystem/dist/index.js"
CASES = "oracle/bash_stub/bypass_cases.jsonl"
DATABASE = "postgresql://race:race@127.0.0.1:5432/race_{}"


@dataclass
class Race:
    against: str
    needs: tuple[str, ...]
    runs: list[tuple[str, str]]                  # the result's file name, and the command
    quick: str = ""                              # options that make each command short
    env: dict[str, str] = field(default_factory=dict)


RACES = {
    "shell_checker": Race("a first-word allow list, a regex, shlex and bashlex", ("python", "bubblewrap"), [
        ("shell_checker_bash.jsonl", f"{{py}} oracle/bash_stub/run_oracle.py {CASES} {{out}} --jobs 4"),
        ("shell_checker.json", f"{{py}} bench/shell_checker/race_shell.py bypass {{bin}} {CASES} "
                               "{races}/shell_checker_bash.jsonl --out {out}")]),
    "file_server": Race("the reference MCP file server, 2025.3.28 and 2.5.0", ("python", "node"), [
        ("file_server_ours.json", "{py} bench/file_server/cve_check.py '{bin} {{root}}' --out {out}"),
        ("file_server_current.json", f"{{py}} bench/file_server/cve_check.py '{{node}} {SERVERS}/current/{ENTRY} "
                                     "{{root}}' --out {out}"),
        ("file_server_old.json", f"{{py}} bench/file_server/cve_check.py '{{node}} {SERVERS}/old/{ENTRY} {{{{root}}}}' "
                                 "--read-name read_file --out {out}"),
        ("file_server_operations_ours.txt", "{py} bench/file_server/fs_bench.py check '{bin} {{root}}' --seed 2"),
        ("file_server_operations_current.txt", f"{{py}} bench/file_server/fs_bench.py check '{{node}} "
                                               f"{SERVERS}/current/{ENTRY} {{{{root}}}}' --seed 2"),
        ("file_server_operations_old.txt", f"{{py}} bench/file_server/fs_bench.py check '{{node}} {SERVERS}/old/{ENTRY} "
                                           "{{root}}' --seed 2 --read-name read_file")], "--race 200"),
    "edit_applier": Race("the first match, and a count then a replace", ("python",), [
        ("edit_applier.json", "{py} bench/edit_applier/race_edits.py {bin} --out {out}")], "--n 2000"),
    "html_extractor": Race("trafilatura 2.4.0", ("python", "wcxb"), [
        ("html_extractor_ours.txt", "{py} bench/html_extractor/extract_bench.py ours {bin} test {races}/pages_ours.json"),
        ("html_extractor_trafilatura.txt", "{py} bench/html_extractor/extract_bench.py traf test {races}/pages_traf.json"),
        ("html_extractor_score_ours.txt", "{py} bench/html_extractor/extract_bench.py score test {races}/pages_ours.json"),
        ("html_extractor_score_trafilatura.txt",
         "{py} bench/html_extractor/extract_bench.py score test {races}/pages_traf.json")]),
    "tool_guard": Race("the same fourteen rules in Python's re", ("python",), [
        ("tool_guard_documents.txt", "{py} bench/tool_guard/guard_bench.py gen {races}/guard.req {races}/guard.exp --seed 2"),
        ("tool_guard_check.txt", "{py} bench/tool_guard/guard_bench.py check {races}/guard.req {races}/guard.exp {bin}"),
        ("tool_guard_time.txt", "{py} bench/tool_guard/guard_bench.py time {races}/guard.req {bin} --repeat 7"),
        ("tool_guard_worst.txt", "{py} bench/tool_guard/guard_bench.py redos {bin}")]),
    "stream_calls": Race("waiting for the end, and parsing again after every piece", ("python",), [
        ("stream_calls.json", "{py} bench/stream_calls/race_stream.py {bin} --out {out}")]),
    "dispatcher": Race("one after another, and all at once", ("python",), [
        ("dispatcher.json", "{py} bench/dispatcher/race_dispatch.py {bin} --out {out}")], "--batches 10"),
    "memo_cache": Race("a key of sorted JSON, in Python and in JavaScript", ("python", "node"), [
        ("memo_cache.json", "{py} bench/memo_cache/race_memo.py {bin} --node {node} --out {out}")], "--calls 100"),
    "grammar_masks": Race("XGrammar 0.2.9 and llguidance 1.11.0", ("python", "tokenizer"), [
        ("grammar_masks.json", "{py} bench/grammar_masks/race_masks.py {bin} {table} {tokenizer} --out {out}")],
        "--schemas 3 --check 10"),
    "packer": Race("trimming the oldest messages, as LangChain does", ("python",), [
        ("packer.json", "{py} bench/packer/race_packer.py {bin} --out {out}")], "--sessions 6"),
    "chat_renderer": Race("Hugging Face's apply_chat_template", ("python", "tokenizer"), [
        ("chat_renderer_check.txt",
         "{py} bench/chat_renderer/render_bench.py check {bin} {table} {tokenizer} --seed 2 --chats 1500"),
        ("chat_renderer_time.txt",
         "{py} bench/chat_renderer/render_bench.py time {bin} {table} {tokenizer} --seed 2 --chats 1000")]),
    "tokenizer": Race("Hugging Face's tokenizer on the whole text", ("python", "tokenizer"), [
        ("tokenizer.txt", "{py} bench/tokenizer/tok_bench.py turns {bin} {table} {tokenizer}/tokenizer.json --seed 2 "
                          "--transcripts 20 --turns 50")]),
    "request_queue": Race("first come first served", ("python",), [
        ("request_queue.json", "{py} bench/request_queue/race_queue.py {bin} --out {out}")], "--seeds 3"),
    "kv_router": Race("round robin, least loaded, and sticky sessions", ("python",), [
        ("kv_router.json", "{py} bench/kv_router/race_router.py {bin} --out {out}")], "--seeds 3 --conversations 100"),
    "budget_gateway": Race("a check before the call and an add after it", ("python",), [
        ("budget_gateway.json", "{py} bench/budget_gateway/race_gateway.py race {bin} --out {out}")], "--rounds 2"),
    "budget_gateway_litellm": Race("LiteLLM 1.114.2, a budget for a key and one for the proxy", ("litellm",), [
        ("budget_gateway_litellm_key.json", "{litellm} bench/budget_gateway/race_litellm.py --scope key --out {out}"),
        ("budget_gateway_litellm_proxy.json",
         "{litellm} bench/budget_gateway/race_litellm.py --scope proxy --out {out}")]),
    "memory_index": Race("SQLite's full-text search and bm25s 0.3.17", ("python",), [
        ("memory_index.json", "{py} bench/memory_index/race_index.py {bin} --out {out}")],
        "--sizes 10000 --pairs 50 --bm25s-pairs 2"),
    "checkpoint_store": Race("a rename with no sync, a rename with one sync, and the same steps in Python", ("python", "lazyfs"), [
        ("checkpoint_store_saves.json", "{py} oracle/lazyfs/race_store.py saves --rattle {bin} --out {out}"),
        ("checkpoint_store_cuts.json", "{py} oracle/lazyfs/race_store.py cuts --rattle {bin} --jobs {jobs} --out {out}")],
        "--trials 40 --runs 20"),
    "message_bus": Race("Redis pub/sub", ("python", "redis"), [
        ("message_bus.txt", "{py} bench/message_bus/race_redis.py bus {bin}"),
        ("message_bus_redis.txt", "{py} bench/message_bus/race_redis.py redis")])}


# ---- getting what a race needs --------------------------------------------------------------------------------------

def sh(script: str) -> None:
    """One step of a set-up, stopped at its first error."""
    subprocess.run(["bash", "-euo", "pipefail", "-c", script], cwd=ROOT, check=True)


@functools.lru_cache(maxsize=1)
def fresh_package_lists() -> None:
    """A machine that was set up a while ago asks for package files that the mirrors no longer have."""
    sh("sudo apt-get update -q > /dev/null")


def apt(*packages: str) -> None:
    fresh_package_lists()
    sh("sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q " + " ".join(packages) + " > /dev/null")


def get_python() -> None:
    if not PY.exists():
        sh("python3 -m venv work/venv")
    sh("work/venv/bin/pip install -q torch==2.16.0 --index-url https://download.pytorch.org/whl/cpu\n"
       "work/venv/bin/pip install -q -r scripts/race_requirements.txt")


def get_node() -> None:
    """Node 24, its sha256 checked, and the reference file server before and after its two escapes were fixed."""
    sh("""
    base=https://nodejs.org/dist/v24.24.0 file=node-v24.24.0-linux-x64.tar.xz
    mkdir -p work/downloads work/node work/reference_file_servers/{current,old}
    curl -fsSL "$base/$file" -o "work/downloads/$file"
    curl -fsSL "$base/SHASUMS256.txt" | grep " $file\\$" | (cd work/downloads && sha256sum --check --quiet -)
    tar -xJf "work/downloads/$file" -C work/node --strip-components=1
    export PATH="$PWD/work/node/bin:$PATH"
    for pair in current=2.5.0 old=2025.3.28; do
      (cd "work/reference_file_servers/${pair%%=*}" && npm init -y > /dev/null &&
       npm install --no-audit --no-fund --silent "@modelcontextprotocol/server-filesystem@${pair#*=}")
    done""")


def get_litellm() -> None:
    """LiteLLM's proxy, and two empty databases, so neither run sees the other's spending."""
    apt("postgresql")
    sh("""
    [ -x work/venv-litellm/bin/python ] || python3 -m venv work/venv-litellm
    work/venv-litellm/bin/pip install -q "litellm[proxy]==1.114.2" prisma==0.15.0 httpx==0.29.0
    sudo systemctl start postgresql
    export PATH="$PWD/work/venv-litellm/bin:$PATH"
    schema=$(python -c "import litellm.proxy, pathlib; print(pathlib.Path(litellm.proxy.__path__[0]) / 'schema.prisma')")
    sudo -u postgres psql -qc "CREATE USER race WITH PASSWORD 'race'" || true
    for name in race_key race_proxy; do
      sudo -u postgres psql -qc "CREATE DATABASE $name OWNER race" || true
      export DATABASE_URL="postgresql://race:race@127.0.0.1:5432/$name"
      prisma generate --schema "$schema" > /dev/null
      prisma db push --schema "$schema" --accept-data-loss --skip-generate > /dev/null
    done""")


def get_bubblewrap() -> None:
    apt("bubblewrap", "strace")
    # Ubuntu 24.04 keeps programs from making the namespace that bubblewrap needs, until the next restart
    sh("sudo sysctl -q -w kernel.apparmor_restrict_unprivileged_userns=0 || true")


GET = {"python": get_python, "node": get_node, "litellm": get_litellm, "bubblewrap": get_bubblewrap,
       "redis": lambda: apt("redis-server"), "lazyfs": lambda: sh("scripts/get_lazyfs.sh"),
       "tokenizer": lambda: sh("python3 scripts/fetch_race_data.py tokenizer"),
       "wcxb": lambda: sh("python3 scripts/fetch_race_data.py wcxb")}


# ---- running --------------------------------------------------------------------------------------------------------

def run(name: str, quick: bool) -> bool:
    race, good = RACES[name], True
    program = name.removesuffix("_litellm")
    env = dict(os.environ, HF_HUB_OFFLINE="1", TOKENIZERS_PARALLELISM="false", PYTHONDONTWRITEBYTECODE="1")
    for file, command in race.runs:
        out = OUT / file
        text = command.format(py=f"{PY} -X utf8", litellm=LITELLM, bin=_run.path(program), out=out, races=OUT, node=NODE,
                              table=_run.TABLE, tokenizer=WORK / "tokenizer", jobs=min(24, 3 * (os.cpu_count() or 1)))
        if quick and race.quick:
            known = subprocess.run(shlex.split(text) + ["--help"], cwd=ROOT, env=env, capture_output=True, text=True).stdout
            options = shlex.split(race.quick)
            for option, value in zip(options[::2], options[1::2]):
                if option in known:              # not every command of a race has each option
                    text += f" {option} {value}"
        if name.endswith("_litellm"):
            env["DATABASE_URL"] = DATABASE.format("key" if "scope key" in text else "proxy")
            env["PATH"] = f"{LITELLM.parent}{os.pathsep}{os.environ['PATH']}"
        start = time.monotonic()
        done = subprocess.run(shlex.split(text), cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace")
        printed = out if "{out}" not in command else out.with_suffix(".log")
        printed.write_text(done.stdout, encoding="utf-8")
        ok = done.returncode == 0
        good &= ok
        print(f"{'ok    ' if ok else 'FAILED'} {time.monotonic() - start:6.1f} s  {out.relative_to(ROOT).as_posix()}", flush=True)
        if not ok:
            print("    " + "\n    ".join(done.stdout.splitlines()[-15:]))
    return good


def main() -> int:
    ap = argparse.ArgumentParser(description="run the races again")
    ap.add_argument("what", choices=["list", "setup", "run"])
    ap.add_argument("names", nargs="*")
    ap.add_argument("--quick", action="store_true", help="a short run, to see that a race works")
    a = ap.parse_args()
    if unknown := set(a.names) - set(RACES):
        ap.error(f"no race is called {', '.join(sorted(unknown))}")
    names = a.names or list(RACES)
    if a.what == "list":
        for name in names:
            print(f"{name:23s} against {RACES[name].against}\n{'':23s} needs {', '.join(RACES[name].needs)}")
        return 0
    WORK.mkdir(exist_ok=True)
    if a.what == "setup":
        if not shutil.which("curl"):
            ap.error("curl is missing")
        for need in dict.fromkeys(n for name in names for n in RACES[name].needs):
            start = time.monotonic()
            GET[need]()
            print(f"ready: {need}, {time.monotonic() - start:.0f} s", flush=True)
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    bad = [name for name in names if not run(name, a.quick)]
    print(f"{len(names) - len(bad)} of {len(names)} races ran" + (f", look at {', '.join(bad)}" if bad else ""))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
