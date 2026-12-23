"""The command line.

    python -m rattle_agents demo            one small example for each of the eighteen parts
    python -m rattle_agents list            the programs, and the class that calls each
    python -m rattle_agents path NAME       where a program is, for an MCP client or a script
    python -m rattle_agents verify          compare every program and the table with their recorded sha256
"""
from __future__ import annotations

import hashlib
import sys

import rattle_agents

from . import _run


def programs() -> dict[str, str]:
    """Each program, and the class that calls it."""
    return {c.PROGRAM: c.__name__ for c in vars(rattle_agents).values() if getattr(c, "PROGRAM", "")}


def verify() -> int:
    good = total = 0
    for folder in ("bin", "tables"):
        for line in (_run.HERE / folder / "SHA256SUMS").read_text(encoding="ascii").splitlines():
            want, name = line.split()
            p = _run.HERE / folder / name
            same = p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == want
            good, total = good + same, total + 1
            if not same:
                print(f"{folder}/{name}: {'another file' if p.is_file() else 'missing'}")
    print(f"{good} of {total} files have the recorded sha256")
    return 0 if good == total else 1


def main(argv: list[str]) -> int:
    what = argv[0] if argv else ""
    if what == "demo":
        from . import demo
        return demo.main()
    if what == "list":
        called = programs()
        for name in _run.PROGRAMS:
            print(f"{name:18s} {called[name]}")
        return 0
    if what == "path" and len(argv) == 2:
        print(_run.path(argv[1]))
        return 0
    if what == "verify":
        return verify()
    print(__doc__.strip(), file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (_run.NotSupported, FileNotFoundError, ValueError) as e:
        sys.exit(f"rattle_agents: {e}")
