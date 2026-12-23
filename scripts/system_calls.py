"""Watch every program with strace while it works, and compare its system calls with the list that its proof allows.

    python3 scripts/system_calls.py                  every program
    python3 scripts/system_calls.py file_server      the ones named

The proof is about Rattle's model of Linux. This looks at the real kernel from outside, on the examples of
`python -m rattle_agents demo`. Needs strace (`sudo apt install strace`). The traces go to work/system_calls/.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from rattle_agents import _run, demo  # noqa: E402

OUT = ROOT / "work" / "system_calls"

# What the proofs allow besides memory and waiting on locks. For a server it covers each worker's loop.
READ_AND_WRITE = {"read", "write"}
ANSWER_CONNECTIONS = {"accept4", "read", "sendto", "close"}
ALLOWED = {
    "shell_checker": READ_AND_WRITE, "edit_applier": READ_AND_WRITE, "html_extractor": READ_AND_WRITE,
    "tool_guard": READ_AND_WRITE, "stream_calls": READ_AND_WRITE, "grammar_masks": READ_AND_WRITE,
    "packer": READ_AND_WRITE, "chat_renderer": READ_AND_WRITE, "tokenizer": READ_AND_WRITE,
    "file_server": {"read", "write", "openat2", "close", "statx", "getdents64", "mkdirat", "renameat2"},
    "checkpoint_store": {"openat", "read", "write", "fsync", "close", "renameat2"},
    "dispatcher": ANSWER_CONNECTIONS | {"socket", "connect", "setsockopt"},
    "memo_cache": ANSWER_CONNECTIONS, "request_queue": ANSWER_CONNECTIONS, "kv_router": ANSWER_CONNECTIONS,
    "budget_gateway": ANSWER_CONNECTIONS, "memory_index": ANSWER_CONNECTIONS, "message_bus": ANSWER_CONNECTIONS}
SERVERS = {name for name, calls in ALLOWED.items() if "accept4" in calls}
MEMORY_AND_LOCKS = {"mmap", "munmap", "mremap", "madvise", "futex"}
# Before a program's own code, and after it: the system starts a process or a thread, and ends it
START_AND_END = {"execve", "sysinfo", "getrlimit", "prlimit64", "rt_sigprocmask", "rt_sigaction", "exit_group", "exit",
                 "sigaltstack", "arch_prctl", "set_tid_address", "set_robust_list", "rseq", "gettid", "sched_yield"}
# A server's first thread opens the port and starts the other workers, and then becomes the last worker itself. The part
# before its first accept4 is stated in the source, not proved.
SET_UP = {"socket", "setsockopt", "bind", "listen", "clone", "clone3", "getrandom", "mprotect"}

NAME = re.compile(r"^(\d+)\s+(?:<\.\.\. )?([a-z_][a-z0-9_]*)")
EXAMPLE = {function.__name__: function for _, function in demo.EXAMPLES}


def trace(name: str) -> list[Path]:
    """Run the program's example with a wrapper around the program, and return the traces."""
    folder = OUT / name
    shutil.rmtree(folder, ignore_errors=True)
    wrappers = folder / "bin"
    wrappers.mkdir(parents=True)
    for other in _run.PROGRAMS:
        real = _run.HERE / "bin" / other
        text = f'exec "{real}" "$@"\n'
        if other == name:                        # -D keeps the program a child of the client, which has to stop it
            text = f'exec strace -D -f -qq -o "{folder}/$$.trace" "{real}" "$@"\n'
        (wrappers / other).write_text("#!/bin/sh\n" + text, encoding="utf-8")
        (wrappers / other).chmod(0o755)
    os.environ["RATTLE_AGENTS_BIN"] = str(wrappers)
    try:
        EXAMPLE[name]()
    finally:
        del os.environ["RATTLE_AGENTS_BIN"]
    traces = sorted(folder.glob("*.trace"))
    size, end = -1, time.monotonic() + 10
    while time.monotonic() < end and size != (size := sum(t.stat().st_size for t in traces)):
        time.sleep(0.2)                          # strace writes the last lines just after the program ends
    return traces


def calls(name: str) -> tuple[set[str], set[str], list[str]]:
    """The program's own calls, a server's set-up calls, and the lines that its list does not allow."""
    own, set_up, wrong = set(), set(), []
    for path in trace(name):
        first, starting = None, name in SERVERS
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not (m := NAME.match(line)):
                continue
            thread, call = m.groups()
            first = first or thread
            if call in MEMORY_AND_LOCKS | START_AND_END:
                continue
            if starting and thread == first:
                starting = call != "accept4"
            if starting and thread == first:
                set_up.add(call)
                if call not in SET_UP:
                    wrong.append(line)
                continue
            own.add(call)
            to_another_place = name not in ("file_server", "checkpoint_store") and re.match(r"\d+\s+write\((?!1,)", line)
            if call not in ALLOWED[name] or to_another_place:
                wrong.append(line)
    return own, set_up, wrong


def main() -> int:
    ap = argparse.ArgumentParser(description="compare the real system calls with the proved lists")
    ap.add_argument("programs", nargs="*", default=[])
    a = ap.parse_args()
    if not shutil.which("strace"):
        ap.error("strace is not installed")
    names, bad = a.programs or _run.PROGRAMS, 0
    for name in names:
        own, set_up, wrong = calls(name)
        good = own and not wrong
        bad += not good
        print(f"{'ok ' if good else 'BAD'} {name:17s} {', '.join(sorted(own))}"
              + (f"  (set-up: {', '.join(sorted(set_up))})" if set_up else ""), flush=True)
        for line in wrong[:8]:
            print("      not on the list: " + line[:150])
    print(f"\n{len(names) - bad} of {len(names)} programs made only the calls on their list")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
