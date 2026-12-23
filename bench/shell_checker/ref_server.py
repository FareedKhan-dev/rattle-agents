"""The grammar reference behind the service protocol: a test double for compare.py.

    python3 ref_server.py < requests > replies

It reads the whole request stream, as the service does, and answers each command with `grammar_ref.check`. Run
through compare.py it must agree on every case, which checks the driver's encoding and decoding.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grammar_ref  # noqa: E402


def main() -> None:
    sys.setrecursionlimit(10000)
    data = sys.stdin.buffer.read()
    out = bytearray()
    allow, have_allow, i = set(), False, 0
    while i < len(data):
        if len(data) - i < 8:
            out += b"B"
            break
        n = int.from_bytes(data[i:i + 8], "little")
        if n > len(data) - i - 8:
            out += b"B"
            break
        record = data[i + 8:i + 8 + n]
        i += 8 + n
        if not have_allow:
            allow = {x for x in record.split(b"\n") if x}
            have_allow = True
            continue
        names, why = grammar_ref.check(record)
        if names is None:
            out += b"R" + bytes([why[0]]) + why[1].to_bytes(8, "little")
            continue
        out += b"A" if all(x in allow for x in names) else b"D"
        out += len(names).to_bytes(8, "little")
        for x in names:
            out += len(x).to_bytes(8, "little") + x
    sys.stdout.buffer.write(bytes(out))


if __name__ == "__main__":
    main()
