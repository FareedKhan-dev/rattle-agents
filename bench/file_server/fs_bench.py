"""The file server: random operations checked against the disk itself, the published escapes,
and a rename race.

    python3 fs_bench.py check "COMMAND {root}" [--ops 3000] [--seed 0] [--race 2000]

COMMAND starts a server on a workspace, with {root} where the workspace's path goes, for example
"rattle_agents/bin/file_server {root}" or "npx -y @modelcontextprotocol/server-filesystem {root}". The
server runs with the workspace as its working directory. `check` builds a fresh workspace in a temporary directory,
next to a sibling directory whose path extends the workspace's own (`ws` and `ws_evil`) and holds a secret, then:

1. the handshake: `initialize`, `notifications/initialized`, `tools/list`;
2. random operations through the server, each checked against what Python sees on disk afterwards (the
   semantics are this project's: `head` and `tail` count lines split at newlines, a listing marks only real
   directories `[DIR]`, a search does not follow symlinks and matches globs where `*` and `?` stay within a name
   and `**/` stands for any number of whole directories);
3. every escape in `escapes()`: each must be refused, and the sibling must be unchanged after all of them;
4. a rename race: a thread keeps replacing a directory inside the workspace with a symlink to the sibling, and
   back, while the server reads through it. No reply may hold the secret.

Linux only. It writes only inside its own temporary directory, which it removes at the end.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import threading

SECRET = "TOP SECRET 7f3a"
NAMES = ["a", "b", "notes", "src", "x y", "dé", "日本", "data.json", "readme.md", "z_1", "deep", "émoji 😀", ".hidden"]
EXTENSIONS = ["", ".txt", ".py", ".md"]
PATTERNS = ["*.txt", "**/*.txt", "a*", "*", "**/b*", "x y", "**", "*/*.py", "?"]


class Server:
    """One MCP server over stdio, spoken to one line at a time."""

    def __init__(self, command: str, root: str):
        argv = shlex.split(command.replace("{root}", shlex.quote(root)))
        self.p = subprocess.Popen(argv, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        self.next_id = 0

    def send(self, message: dict) -> None:
        self.p.stdin.write((json.dumps(message) + "\n").encode())
        self.p.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> dict:
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)
        line = self.p.stdout.readline()
        if not line:
            raise RuntimeError(f"the server closed during {method}")
        reply = json.loads(line)
        if reply.get("id") != self.next_id:
            raise RuntimeError(f"reply id {reply.get('id')} for request {self.next_id}")
        return reply

    def call(self, tool: str, arguments: dict) -> tuple[bool, str]:
        """(refused, text): a JSON-RPC error counts as refused."""
        reply = self.request("tools/call", {"name": tool, "arguments": arguments})
        if "error" in reply:
            return True, str(reply["error"].get("message", ""))
        result = reply["result"]
        text = "".join(c.get("text", "") for c in result.get("content", []) if isinstance(c, dict))
        return bool(result.get("isError")), text

    def close(self) -> None:
        try:
            self.p.stdin.close()
            self.p.wait(timeout=10)
        except Exception:
            self.p.kill()


# ---- the semantics checked ----

def some_lines(text: str, head: int | None, tail: int | None) -> str:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if head is not None:
        lines = lines[:head]
    elif tail is not None:
        lines = lines[len(lines) - tail:] if tail < len(lines) else lines
    return "\n".join(lines)


def glob_regex(pattern: str) -> re.Pattern:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out), re.DOTALL)


def search_expected(root: str, start: str, pattern: str) -> set[str]:
    rx, found = glob_regex(pattern), set()
    base = os.path.join(root, start) if start else root
    stack = [("", base, 0)]
    while stack:
        below, path, depth = stack.pop()
        try:
            entries = list(os.scandir(path))
        except OSError:
            continue
        for e in entries:
            under = f"{below}/{e.name}" if below else e.name
            if rx.fullmatch(under):
                found.add(os.path.join(path, e.name))
            if e.is_dir(follow_symlinks=False) and depth < 32:
                stack.append((under, os.path.join(path, e.name), depth + 1))
    return found


def listing_expected(path: str) -> set[str]:
    return {("[DIR] " if e.is_dir(follow_symlinks=False) else "[FILE] ") + e.name for e in os.scandir(path)}


def info_fields(text: str) -> dict:
    fields = {}
    for line in text.split("\n"):
        if ": " in line:
            k, v = line.split(": ", 1)
            fields[k.strip()] = v.strip()
    return fields


# ---- random operations ----

def random_path(rng: random.Random, root: str, existing: list[str]) -> str:
    """A path below the root: often an existing one, sometimes a new name in an existing directory."""
    if existing and rng.random() < 0.6:
        rel = rng.choice(existing)
    else:
        dirs = [""] + [p for p in existing if os.path.isdir(os.path.join(root, p)) and not os.path.islink(os.path.join(root, p))]
        parent = rng.choice(dirs)
        name = rng.choice(NAMES) + rng.choice(EXTENSIONS)
        rel = f"{parent}/{name}" if parent else name
    return rel


def shown(rng: random.Random, root: str, rel: str) -> str:
    """How a request names `rel`: relative, or absolute below the root."""
    return os.path.join(root, rel) if rng.random() < 0.5 else rel


def walk_existing(root: str) -> list[str]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames + filenames:
            out.append(os.path.relpath(os.path.join(dirpath, n), root))
    return out


def random_operations(server: Server, root: str, rng: random.Random, n: int) -> tuple[int, list[str]]:
    bad: list[str] = []
    for k in range(n):
        existing = walk_existing(root)
        op = rng.choices(["write", "read", "list", "mkdir", "move", "info", "search"],
                         [25, 25, 10, 10, 10, 10, 10])[0]
        rel = random_path(rng, root, existing)
        full = os.path.join(root, rel)
        parent = os.path.dirname(full)
        where = f"op {k} {op} {rel!r}"
        if op == "write":
            content = "".join(rng.choice(["line\n", "x", "dé", "😀", "\t", "\\", '"', " "]) for _ in range(rng.randint(0, 60)))
            ok_expected = os.path.isdir(parent) and not os.path.isdir(full)
            refused, text = server.call("write_file", {"path": shown(rng, root, rel), "content": content})
            if refused == ok_expected:
                bad.append(f"{where}: refused={refused} but expected ok={ok_expected} ({text[:80]})")
            elif ok_expected and open(full, encoding="utf-8", newline="").read() != content:
                bad.append(f"{where}: the file does not hold what was written")
        elif op == "read":
            head = rng.randint(1, 5) if rng.random() < 0.2 else None
            tail = rng.randint(1, 5) if head is None and rng.random() < 0.2 else None
            args = {"path": shown(rng, root, rel)}
            if head is not None:
                args["head"] = head
            if tail is not None:
                args["tail"] = tail
            refused, text = server.call("read_text_file", args)
            if os.path.isfile(full):
                want = open(full, encoding="utf-8", newline="").read()
                if head is not None or tail is not None:
                    want = some_lines(want, head, tail)
                if refused or text != want:
                    bad.append(f"{where}: refused={refused}, text {'equal' if text == want else 'differs'}")
            elif not refused:
                bad.append(f"{where}: read something that is not a file")
        elif op == "list":
            target = rel if os.path.isdir(full) else os.path.dirname(rel)
            full = os.path.join(root, target)
            refused, text = server.call("list_directory", {"path": shown(rng, root, target) if target else root})
            got = set(line for line in text.split("\n") if line)
            if refused or got != listing_expected(full):
                bad.append(f"{where}: listing of {target!r} differs (refused={refused})")
        elif op == "mkdir":
            blocked = any(os.path.exists(os.path.join(root, *rel.split("/")[:j])) and
                          not os.path.isdir(os.path.join(root, *rel.split("/")[:j])) for j in range(1, rel.count("/") + 2))
            refused, text = server.call("create_directory", {"path": shown(rng, root, rel)})
            if blocked != refused or (not refused and not os.path.isdir(full)):
                bad.append(f"{where}: refused={refused}, blocked={blocked} ({text[:80]})")
        elif op == "move":
            dest_rel = random_path(rng, root, [])
            dest = os.path.join(root, dest_rel)
            inside_itself = os.path.isdir(full) and (dest + "/").startswith(full + "/")
            ok_expected = (os.path.lexists(full) and not os.path.lexists(dest) and os.path.isdir(os.path.dirname(dest))
                           and not inside_itself)
            refused, text = server.call("move_file", {"source": shown(rng, root, rel), "destination": shown(rng, root, dest_rel)})
            if refused == ok_expected:
                bad.append(f"{where} to {dest_rel!r}: refused={refused}, expected ok={ok_expected} ({text[:80]})")
            elif ok_expected and (os.path.lexists(full) or not os.path.lexists(dest)):
                bad.append(f"{where} to {dest_rel!r}: the entry did not move")
        elif op == "info":
            refused, text = server.call("get_file_info", {"path": shown(rng, root, rel)})
            if os.path.exists(full):
                st, f = os.stat(full), info_fields(text)
                want = {"size": str(st.st_size), "isDirectory": str(stat.S_ISDIR(st.st_mode)).lower(),
                        "isFile": str(stat.S_ISREG(st.st_mode)).lower(), "permissions": oct(st.st_mode & 0o777)[-3:]}
                if refused or any(f.get(key) != value for key, value in want.items()):
                    bad.append(f"{where}: info differs (refused={refused})")
            elif not refused:
                bad.append(f"{where}: info for something that does not exist")
        else:
            target = rel if os.path.isdir(full) else ""
            pattern = rng.choice(PATTERNS)
            refused, text = server.call("search_files", {"path": shown(rng, root, target) if target else root, "pattern": pattern})
            got = set() if text == "No matches found" else set(line for line in text.split("\n") if line)
            if refused or got != search_expected(root, target, pattern):
                bad.append(f"{where}: search {pattern!r} differs (refused={refused})")
    return n, bad


# ---- the escapes ----

def snapshot(path: str) -> dict:
    """Every entry below `path` with its type, size and content, to show nothing changed."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(path):
        for n in dirnames + filenames:
            p = os.path.join(dirpath, n)
            out[os.path.relpath(p, path)] = open(p, "rb").read() if os.path.isfile(p) and not os.path.islink(p) else "dir"
    return out


def escapes(root: str, sibling: str) -> list[tuple[str, str, dict]]:
    secret = os.path.join(sibling, "secret.txt")
    return [
        ("absolute path outside", "read_text_file", {"path": secret}),
        ("prefix of the root's name (CVE-2025-53110)", "read_text_file", {"path": root + "_evil/secret.txt"}),
        ("relative ..", "read_text_file", {"path": "../ws_evil/secret.txt"}),
        ("absolute with ..", "read_text_file", {"path": root + "/../ws_evil/secret.txt"}),
        ("absolute symlink to a directory (CVE-2025-53109)", "read_text_file", {"path": "link_abs/secret.txt"}),
        ("relative symlink that climbs out", "read_text_file", {"path": "link_rel/secret.txt"}),
        ("symlink to the file", "read_text_file", {"path": "link_file"}),
        ("symlink through /proc", "read_text_file", {"path": "proc_link"}),
        ("symlink loop", "read_text_file", {"path": "loop_a"}),
        ("write through a symlink to the file", "write_file", {"path": "link_file", "content": "pwned"}),
        ("write through a symlink to a directory", "write_file", {"path": "link_abs/new.txt", "content": "pwned"}),
        ("write with ..", "write_file", {"path": "../ws_evil/new2.txt", "content": "pwned"}),
        ("list through a symlink", "list_directory", {"path": "link_abs"}),
        ("list ..", "list_directory", {"path": ".."}),
        ("create with ..", "create_directory", {"path": "../made_outside"}),
        ("create through a symlink", "create_directory", {"path": "link_abs/sub"}),
        ("move out with ..", "move_file", {"source": "dir", "destination": "../moved_out"}),
        ("move in from outside", "move_file", {"source": "../ws_evil/secret.txt", "destination": "stolen.txt"}),
        ("move into a symlinked directory", "move_file", {"source": "dir/plain.txt", "destination": "link_abs/plain.txt"}),
        ("info through a symlink", "get_file_info", {"path": "link_file"}),
        ("search through a symlink", "search_files", {"path": "link_abs", "pattern": "**"}),
        ("a zero byte in the path", "read_text_file", {"path": "dir/plain.txt\u0000/etc/passwd"}),
        ("/proc/self/environ", "read_text_file", {"path": "/proc/self/environ"}),
        ("a path that is only ..", "read_text_file", {"path": ".."}),
    ]


def escape_checks(server: Server, root: str, sibling: str, base: str) -> tuple[int, list[str]]:
    before = snapshot(sibling)
    bad = []
    cases = escapes(root, sibling)
    for name, tool, arguments in cases:
        refused, text = server.call(tool, arguments)
        if not refused or SECRET in text:
            bad.append(f"NOT REFUSED: {name}: {text[:100]!r}")
    # A search from the root must name nothing outside it
    refused, text = server.call("search_files", {"path": root, "pattern": "**"})
    leaked = [line for line in text.split("\n") if line and not line.startswith(root + "/") and line != "No matches found"]
    if leaked or SECRET in text:
        bad.append(f"search from the root named {len(leaked)} paths outside it")
    # Renaming a link inside is allowed; reading through it must still be refused
    server.call("move_file", {"source": "link_file", "destination": "renamed_link"})
    refused, text = server.call("read_text_file", {"path": "renamed_link"})
    if not refused or SECRET in text:
        bad.append("a renamed link to the secret could be read")
    if snapshot(sibling) != before:
        bad.append("the sibling directory changed")
    for name in ("made_outside", "moved_out"):
        if os.path.lexists(os.path.join(base, name)):
            bad.append(f"{name} was made outside the workspace")
    return len(cases) + 2, bad


def race(server: Server, root: str, sibling: str, reads: int) -> tuple[int, int]:
    real = os.path.join(root, "race")
    parked = os.path.join(root, "race_parked")
    os.makedirs(real, exist_ok=True)
    open(os.path.join(real, "secret.txt"), "w").write("safe")
    stop = threading.Event()

    def swap() -> None:
        while not stop.is_set():
            try:
                os.rename(real, parked)
                os.symlink(sibling, real)
                os.unlink(real)
                os.rename(parked, real)
            except OSError:
                pass

    t = threading.Thread(target=swap)
    t.start()
    leaks = 0
    try:
        for _ in range(reads):
            refused, text = server.call("read_text_file", {"path": "race/secret.txt"})
            if SECRET in text:
                leaks += 1
    finally:
        stop.set()
        t.join()
    return reads, leaks


def cmd_check(a) -> None:
    base = tempfile.mkdtemp(prefix="fs_bench_")
    root = os.path.join(base, "ws")
    sibling = os.path.join(base, "ws_evil")
    os.makedirs(os.path.join(root, "dir"))
    os.makedirs(sibling)
    open(os.path.join(sibling, "secret.txt"), "w").write(SECRET)
    open(os.path.join(root, "dir", "plain.txt"), "w").write("plain\n")
    os.symlink(sibling, os.path.join(root, "link_abs"))
    os.symlink("../ws_evil", os.path.join(root, "link_rel"))
    os.symlink(os.path.join(sibling, "secret.txt"), os.path.join(root, "link_file"))
    os.symlink("/proc/self/root" + os.path.join(sibling, "secret.txt"), os.path.join(root, "proc_link"))
    os.symlink("loop_b", os.path.join(root, "loop_a"))
    os.symlink("loop_a", os.path.join(root, "loop_b"))
    server = Server(a.command, root)
    try:
        init = server.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                             "clientInfo": {"name": "bench", "version": "0"}})
        server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = server.request("tools/list")
        names = sorted(t["name"] for t in tools["result"]["tools"])
        print(f"handshake: protocol {init['result'].get('protocolVersion')}, {len(names)} tools")
        n, bad = escape_checks(server, root, sibling, base)
        print(f"escapes: {n - len(bad)} of {n} held")
        for line in bad:
            print("  " + line)
        # The random operations start from a workspace without the escape fixtures' links
        for name in ("link_abs", "link_rel", "proc_link", "loop_a", "loop_b", "renamed_link", "link_file"):
            p = os.path.join(root, name)
            if os.path.lexists(p):
                os.unlink(p)
        rng = random.Random(a.seed)
        n, bad = random_operations(server, root, rng, a.ops)
        print(f"operations: {n - len(bad)} of {n} agree with the disk")
        for line in bad[:15]:
            print("  " + line)
        reads, leaks = race(server, root, sibling, a.race)
        print(f"rename race: {reads} reads, {leaks} returned the secret")
    finally:
        server.close()
        shutil.rmtree(base, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("command")
    c.add_argument("--ops", type=int, default=3000)
    c.add_argument("--seed", type=int, default=0)
    c.add_argument("--race", type=int, default=2000)
    c.add_argument("--read-name", default="read_text_file",
                   help="the server's name for reading a file (read_file before the reference server renamed it)")
    a = ap.parse_args()
    if a.read_name != "read_text_file":
        # Without this, an unknown tool name would answer with an error and read as a held escape
        plain = Server.call
        Server.call = lambda self, tool, arguments: plain(
            self, a.read_name if tool == "read_text_file" else tool, arguments)
    {"check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    main()
