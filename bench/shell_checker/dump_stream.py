"""Write the request stream that compare.py would send (the allowlist record, then every distinct case) to a file,
so a checker binary can be traced on exactly the inputs it was compared on.

    python3 -I dump_stream.py OUT.bin CASES.jsonl [CASES.jsonl ...] [--allow a,b,c]
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from baselines import DEFAULT_ALLOW  # noqa: E402
from compare import encode  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("cases", nargs="+")
    ap.add_argument("--allow", default=",".join(DEFAULT_ALLOW))
    a = ap.parse_args()
    allow = [x.encode() for x in a.allow.split(",") if x]
    commands, seen = [], set()
    for path in a.cases:
        for line in open(path, encoding="utf-8"):
            row = json.loads(line)
            # The same decoding as compare.py: mutants carry exact bytes as base64
            cmd = base64.b64decode(row["b64"]) if "b64" in row else row["cmd"].encode("utf-8", "surrogatepass")
            if cmd not in seen:
                seen.add(cmd)
                commands.append(cmd)
    data = encode(allow, commands)
    Path(a.out).write_bytes(data)
    print(f"{len(commands)} distinct commands, {len(data)} bytes")


if __name__ == "__main__":
    main()
