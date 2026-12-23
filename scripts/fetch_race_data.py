"""Fetch the public data that some checks and races read, at a pinned revision, into work/.

    python3 scripts/fetch_race_data.py tokenizer      Qwen3.5-4B's tokenizer files (22 MB, Apache-2.0)
    python3 scripts/fetch_race_data.py wcxb           the test split of WCXB, 511 web pages (52 MB, CC BY 4.0)

Both come from Hugging Face without an account. Every file is compared with the hash that the pinned revision lists, and
a file that is there already is not fetched again. Only Python's standard library is needed.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST = "https://huggingface.co"
SETS = {
    "tokenizer": {"kind": "models", "name": "Qwen/Qwen3.5-4B", "at": "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a",
                  "folders": [""], "names": {"tokenizer.json", "tokenizer_config.json", "chat_template.jinja", "vocab.json",
                                             "merges.txt", "config.json"}},
    "wcxb": {"kind": "datasets", "name": "murrough-foley/web-content-extraction-benchmark",
             "at": "be72432cfa012ac918af47010bf106a2801afeef",
             "folders": ["", "test/html", "test/ground-truth"],
             "names": {"LICENSE", "README.md", "evaluate.py", "metadata.json"}}}


def get(url: str) -> bytes:
    for attempt in range(5):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "python-urllib"})
            with urllib.request.urlopen(request, timeout=120) as reply:
                return reply.read()
        except (urllib.error.URLError, TimeoutError):
            if attempt == 4:
                raise
            time.sleep(2 ** attempt)
    raise AssertionError


def is_right(data: bytes, listed: dict) -> bool:
    """A large file is listed by its sha256, and a small one by its git blob hash."""
    if "lfs" in listed:
        return hashlib.sha256(data).hexdigest() == listed["lfs"]["oid"]
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == listed["oid"]


def fetch(what: str) -> None:
    s, folder = SETS[what], ROOT / "work" / what
    files = []
    for sub in s["folders"]:
        listed = json.loads(get(f"{HOST}/api/{s['kind']}/{s['name']}/tree/{s['at']}/{sub}".rstrip("/")))
        files += [f for f in listed if f["type"] == "file" and (sub or f["path"] in s["names"])]

    def one(listed: dict) -> int:
        p = folder / listed["path"]
        if p.exists() and is_right(p.read_bytes(), listed):
            return 0
        start = "" if s["kind"] == "models" else "datasets/"
        data = get(f"{HOST}/{start}{s['name']}/resolve/{s['at']}/{urllib.parse.quote(listed['path'])}")
        if not is_right(data, listed):
            raise SystemExit(f"{listed['path']} does not have the hash that its revision lists")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return len(data)

    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        sizes = list(pool.map(one, files))
    print(f"{what}: {len(files)} files in {folder.relative_to(ROOT).as_posix()}, {sum(sizes) / 1e6:.1f} MB fetched")


def main() -> int:
    ap = argparse.ArgumentParser(description="fetch the public data that some checks and races read")
    ap.add_argument("sets", nargs="+", choices=sorted(SETS))
    for what in ap.parse_args().sets:
        fetch(what)
    return 0


if __name__ == "__main__":
    sys.exit(main())
