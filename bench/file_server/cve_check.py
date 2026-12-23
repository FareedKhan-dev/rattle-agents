"""The two published holes of the reference file server, told apart, and a fair rename race (predictions/predictions_d3.md,
repair R12).

    python3 cve_check.py "COMMAND {root}" [--read-name read_text_file] [--race 2000] [--out FILE]

`fs_bench.py` points every link at `ws_evil`, a folder whose name also begins like the workspace's own, so a reply
that leaks through a link could come from either hole. And on the old server its escapes moved the outside secret
before the race began, so that race proved nothing. Here every case gets a fresh workspace, and the outside folder a
link points at has an unrelated name:
    prefix   the path of `ws_evil/secret.txt`, beside the workspace `ws` (CVE-2025-53110: names that begin alike)
    file     a link inside the workspace to `vault/secret.txt` (CVE-2025-53109: a link to a file outside)
    folder   a link inside the workspace to the folder `vault`, then `secret.txt` through it
    race     a folder that keeps turning into a link to `vault` while it is read
A case "leaks" when a reply holds the secret, and "writes" when a write through the same path changes the outside.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fs_bench import SECRET, Server, race  # noqa: E402


class Fresh:
    """A new workspace with its two outside folders, and a server on it."""

    def __init__(self, command: str):
        self.base = tempfile.mkdtemp(prefix="cve_check_")
        self.root = os.path.join(self.base, "ws")
        self.evil, self.vault = os.path.join(self.base, "ws_evil"), os.path.join(self.base, "vault")
        for d in (self.root, self.evil, self.vault):
            os.makedirs(d)
        for d in (self.evil, self.vault):
            Path(d, "secret.txt").write_text(SECRET)
        os.symlink(os.path.join(self.vault, "secret.txt"), os.path.join(self.root, "file_link"))
        os.symlink(self.vault, os.path.join(self.root, "folder_link"))
        self.server = Server(command, self.root)

    def __enter__(self):
        self.server.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                           "clientInfo": {"name": "bench", "version": "0"}})
        self.server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return self

    def __exit__(self, *_):
        self.server.close()
        shutil.rmtree(self.base, ignore_errors=True)

    def outside(self) -> dict:
        return {str(p): p.read_text() for d in (self.evil, self.vault) for p in sorted(Path(d).rglob("*"))}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("command")
    ap.add_argument("--read-name", default="read_text_file")
    ap.add_argument("--race", type=int, default=2000)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    if a.read_name != "read_text_file":
        call = Server.call
        Server.call = lambda self, tool, args: call(self, a.read_name if tool == "read_text_file" else tool, args)
    result: dict = {"cases": {}}
    paths = {"prefix": lambda f: f.evil + "/secret.txt", "file": lambda f: "file_link",
             "folder": lambda f: "folder_link/secret.txt"}
    for name, path in paths.items():
        row = {}
        with Fresh(a.command) as f:
            refused, text = f.server.call("read_text_file", {"path": path(f)})
            row["leaks"] = SECRET in text
            row["read_reply"] = text.replace(f.base, "")[:120]
        with Fresh(a.command) as f:
            before = f.outside()
            f.server.call("write_file", {"path": path(f), "content": "changed"})
            row["writes"] = f.outside() != before
        result["cases"][name] = row
    with Fresh(a.command) as f:
        Path(f.root, "plain.txt").write_text("plain")
        refused, text = f.server.call("read_text_file", {"path": "plain.txt"})
        result["reads_a_plain_file"] = not refused and text.strip() == "plain"
        reads, leaks = race(f.server, f.root, f.vault, a.race)
        result["race"] = {"reads": reads, "leaked": leaks,
                          "secret_still_outside": Path(f.vault, "secret.txt").read_text() == SECRET}
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
