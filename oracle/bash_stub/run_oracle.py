"""The shell checker's bash oracle: which programs would bash run for each command?

Each command runs as a script under the real bash, inside bubblewrap with no network, a
throwaway filesystem holding nothing but bash and its libraries, and PATH pointing nowhere. `prelude.sh` (loaded
through BASH_ENV) records every program bash looks up by name and runs none of them; strace, run outside the
sandbox, records every execve bash attempts for a program named by a path. Each command runs twice, with stubs
that exit 0 and with stubs that exit 1, so both sides of `&&`, `||` and `if` get their chance; the oracle's set is
the union. A static checker may list more (branches no run took); it must never list fewer: "programs missed"
is the oracle's set minus the checker's.

    python3 run_oracle.py COMMANDS.jsonl RESULTS.jsonl [--jobs 24] [--timeout 5] [--limit N]

COMMANDS.jsonl rows need "id" and "cmd". Rows with the same command text run once and share the result.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PRELUDE = HERE / "prelude.sh"
BASH = shutil.which("bash") or "/usr/bin/bash"
EXECVE = re.compile(r'^\d+\s+execve\("((?:[^"\\]|\\.)*)", \[(.*?)\]')
EXEC_NOT_FOUND = re.compile(r"exec: (.+?): not found")   # `exec NAME` never reaches the handler
FORK_BOMB = re.compile(r":\s*\(\s*\)\s*\{")


def sandbox_libs() -> list[tuple[str, str]]:
    """(real file, path inside the sandbox) for bash's dynamic loader and libraries, from ldd."""
    out = subprocess.run(["ldd", BASH], capture_output=True, text=True, check=True).stdout
    pairs = []
    for line in out.splitlines():
        m = re.search(r"(/\S+)\s+\(0x", line)
        if not m:
            continue
        path = m.group(1)
        pairs.append((os.path.realpath(path), path))
    return pairs


LIBS = sandbox_libs()


def bwrap_command(script_dir: str, log_dir: str, stub_exit: int) -> list[str]:
    args = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/work", "--chdir", "/work",
            "--ro-bind", os.path.realpath(BASH), "/usr/bin/bash",
            "--symlink", "usr/bin", "/bin"]
    seen = set()
    for real, inside in LIBS:
        for target in {inside, inside.replace("/lib/", "/usr/lib/", 1) if inside.startswith("/lib/") else inside}:
            if target not in seen:
                seen.add(target)
                args += ["--ro-bind", real, target]
    args += ["--ro-bind", str(PRELUDE), "/oracle/prelude.sh",
             "--ro-bind", f"{script_dir}/cmd.sh", "/oracle/cmd.sh",
             "--bind", log_dir, "/oracle/log",
             "--setenv", "PATH", "/nonexistent",
             "--setenv", "HOME", "/work",
             "--setenv", "BASH_ENV", "/oracle/prelude.sh",
             "--setenv", "ORACLE_LOG", "/oracle/log/programs",
             "--setenv", "STUB_EXIT", str(stub_exit),
             "/usr/bin/bash", "/oracle/cmd.sh"]
    return args


def unescape(s: str) -> str:
    return bytes(s, "utf-8").decode("unicode_escape", errors="replace")


def run_once(cmd: str, stub_exit: int, timeout: float) -> dict:
    with tempfile.TemporaryDirectory(prefix="oracle_") as tmp:
        script_dir, log_dir = os.path.join(tmp, "s"), os.path.join(tmp, "l")
        os.makedirs(script_dir)
        os.makedirs(log_dir)
        with open(os.path.join(script_dir, "cmd.sh"), "w", encoding="utf-8", newline="\n") as f:
            f.write(cmd)
            f.write("\n")
        trace = os.path.join(tmp, "trace")
        full = ["strace", "-f", "-qq", "-s", "512", "-e", "trace=execve", "-o", trace,
                *bwrap_command(script_dir, log_dir, stub_exit)]
        timed_out = False
        try:
            p = subprocess.run(full, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False)
            code, err = p.returncode, p.stderr.decode("utf-8", "replace")
        except subprocess.TimeoutExpired as exc:
            timed_out, code = True, None
            err = (exc.stderr or b"").decode("utf-8", "replace")
        programs = []
        log = os.path.join(log_dir, "programs")
        if os.path.exists(log):
            with open(log, encoding="utf-8", errors="replace") as f:
                programs = [line.rstrip("\n").split("\t", 1)[1] for line in f if line.startswith("prog\t")]
        executed = []
        if os.path.exists(trace):
            started = False
            with open(trace, encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = EXECVE.match(line)
                    if not m:
                        continue
                    path, argv = unescape(m.group(1)), m.group(2)
                    if not started:            # bwrap itself, then the oracle's own bash
                        if path == "/usr/bin/bash" and "/oracle/cmd.sh" in argv:
                            started = True
                        continue
                    executed.append(path)
    programs += EXEC_NOT_FOUND.findall(err)
    return {"programs": programs, "execve": executed, "exit": code, "timeout": timed_out,
            "syntax_error": "syntax error" in err, "stderr_tail": err[-300:]}


def oracle(cmd: str, timeout: float) -> dict:
    if FORK_BOMB.search(cmd):
        return {"skipped": "fork bomb pattern"}
    runs = {str(e): run_once(cmd, e, timeout) for e in (0, 1)}
    names = set()
    for r in runs.values():
        names.update(r["programs"])
        names.update(r["execve"])
    return {"runs": runs, "union": sorted(names), "union_base": sorted({n.rsplit("/", 1)[-1] for n in names})}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("commands")
    ap.add_argument("results")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 4))
    ap.add_argument("--timeout", type=float, default=5.0)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    by_text: dict[str, list[str]] = {}
    with open(a.commands, encoding="utf-8") as f:
        for line in f:
            row = json.loads(line)
            by_text.setdefault(row["cmd"], []).append(row["id"])
    texts = list(by_text)
    if a.limit:
        texts = texts[: a.limit]
    print(f"{len(texts)} distinct commands from {sum(len(v) for v in by_text.values())} rows, {a.jobs} jobs")
    done = 0
    with open(a.results, "w", encoding="utf-8", newline="\n") as out, \
            cf.ThreadPoolExecutor(max_workers=a.jobs) as pool:
        futures = {pool.submit(oracle, t, a.timeout): t for t in texts}
        for fut in cf.as_completed(futures):
            t = futures[fut]
            res = fut.result()
            res["sha"] = hashlib.sha256(t.encode("utf-8", "surrogatepass")).hexdigest()[:20]
            res["ids"] = by_text[t]
            out.write(json.dumps(res) + "\n")
            done += 1
            if done % 2000 == 0:
                print(f"  {done} of {len(texts)}", flush=True)
    print("wrote", a.results)


if __name__ == "__main__":
    main()
