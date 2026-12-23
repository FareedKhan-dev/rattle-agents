"""The checkpoint store's crash bench on LazyFS (MIT): simulated power cuts at every step of a checkpoint save.

Needs LazyFS, which scripts/get_lazyfs.sh builds in work/lazyfs-src (or set LAZYFS to its folder). Each trial mounts LazyFS over a root
folder holding the old checkpoint (synced), arms one fault, runs one store with the new checkpoint, cuts power
(LazyFS's crash fault, or "clear-cache" after the store exits), remounts, and reads `state` back:
    consistent  the store said "saved" and `state` is new, or it did not and `state` is old or new;
    lost        the store said "saved" but `state` is old (a durability failure);
    torn        `state` is missing or holds anything else (an atomicity failure).

The stores (each saves standard input as ./state, run in the mounted folder):
    rattle      services/checkpoint_store: write, fsync, close, rename, fsync the folder
    p_full      the same protocol in Python
    t_nosync    write a temporary file and rename it over, no fsync (a common shortcut)
    t_filesync  write, fsync, rename, but never fsync the folder

    python3 crash_bench.py --rattle PATH [--trials 1000] [--seed 0] [--stores rattle,p_full,t_nosync,t_filesync]
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

WORK = Path(__file__).resolve().parents[2] / "work"
LAZY = Path(os.environ.get("LAZYFS", WORK / "lazyfs-src")) / "lazyfs"
MNT, ROOT, FIFO = Path("/tmp/lazyfs.mnt"), Path("/tmp/lazyfs.root"), Path("/tmp/faults.fifo")

PY_STORES = {
    "p_full": "import os,sys\nd=sys.stdin.buffer.read()\nfd=os.open('state.tmp',os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o644)\n"
              "os.write(fd,d)\nos.fsync(fd)\nos.close(fd)\nos.rename('state.tmp','state')\n"
              "fd=os.open('.',os.O_RDONLY)\nos.fsync(fd)\nos.close(fd)\n",
    "t_nosync": "import os,sys\nd=sys.stdin.buffer.read()\nopen('state.tmp','wb').write(d)\nos.replace('state.tmp','state')\n",
    "t_filesync": "import os,sys\nd=sys.stdin.buffer.read()\nf=open('state.tmp','wb')\nf.write(d)\nf.flush()\n"
                  "os.fsync(f.fileno())\nf.close()\nos.replace('state.tmp','state')\n",
}
# one fault per trial: (operation, timing, file pattern, optional target pattern), or a cut after the store exits
FAULTS = [("write", "before", "state.tmp", None), ("write", "after", "state.tmp", None),
          ("fsync", "before", "state.tmp", None), ("fsync", "after", "state.tmp", None),
          ("rename", "before", "state.tmp", "state"), ("rename", "after", "state.tmp", "state"),
          ("fsync", "before", "lazyfs.mnt", None), ("fsync", "after", "lazyfs.mnt", None),
          (None, "exit", None, None)]


def sh(*cmd: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(list(cmd), capture_output=True, text=True, check=check)


def unmount() -> None:
    sh("fusermount3", "-u", str(MNT), check=False)
    sh("fusermount", "-uz", str(MNT), check=False)


def mount() -> None:
    unmount()
    MNT.mkdir(exist_ok=True)
    ROOT.mkdir(exist_ok=True)
    subprocess.run(["./scripts/mount-lazyfs.sh", "-c", "config/default.toml", "-m", str(MNT), "-r", str(ROOT), "-s"],
                   cwd=LAZY, capture_output=True, check=True)
    for _ in range(60):
        if os.path.ismount(MNT) and FIFO.exists():
            return
        time.sleep(0.25)
    raise RuntimeError("LazyFS did not mount")


def fault(cmd: str) -> None:
    with open(FIFO, "w") as f:
        f.write(cmd + "\n")


def seed_old(old: bytes) -> None:
    """The old checkpoint, written straight into the root folder (synced by construction)."""
    for name in os.listdir(ROOT):
        p = ROOT / name
        if p.is_file():
            p.unlink()
    (ROOT / "state").write_bytes(old)
    fd = os.open(ROOT, os.O_RDONLY)
    os.fsync(fd)
    os.close(fd)


def run_store(store: str, rattle: str, data: bytes, timeout: float) -> tuple[bool, str]:
    cmd = [rattle] if store == "rattle" else [sys.executable, "-c", PY_STORES[store]]
    try:
        p = subprocess.run(cmd, input=data, cwd=MNT, capture_output=True, timeout=timeout, check=False)
        return p.returncode == 0, f"exit {p.returncode}"
    except subprocess.TimeoutExpired:
        return False, "timeout"


def trial(store: str, rattle: str, rng: random.Random, timeout: float) -> dict:
    old = b"old checkpoint\n" * rng.randint(1, 4000)
    new = b"NEW checkpoint " + bytes(str(rng.random()), "ascii") + b"\n" * rng.randint(1, 4000)
    seed_old(old)
    mount()
    op, timing, frm, to = rng.choice(FAULTS)
    if op is not None:
        cmd = f"lazyfs::crash::timing={timing}::op={op}::from_rgx={frm}"
        if to:
            cmd += f"::to_rgx={to}"
        fault(cmd)
    saved, how = run_store(store, rattle, new, timeout)
    if os.path.ismount(MNT) and FIFO.exists():
        try:
            fault("lazyfs::clear-cache")       # the power cut, when the armed fault never fired
            time.sleep(0.3)
        except OSError:
            pass
    unmount()
    mount()                                    # LazyFS again over the same root: only synced data remains
    try:
        got = (MNT / "state").read_bytes()
    except FileNotFoundError:
        got = None
    unmount()
    if got == new:
        state = "new"
    elif got == old:
        state = "old"
    else:
        state = "missing" if got is None else "other"
    if state in ("missing", "other"):
        verdict = "torn"
    elif saved and state == "old":
        verdict = "lost"
    else:
        verdict = "consistent"
    return {"store": store, "fault": [op, timing, frm, to], "saved": saved, "how": how, "state": state,
            "verdict": verdict}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rattle", default="")
    ap.add_argument("--trials", type=int, default=1000)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--timeout", type=float, default=10.0)
    ap.add_argument("--stores", default="rattle,p_full,t_nosync,t_filesync")
    ap.add_argument("--out", default=str(WORK / "crash_bench.jsonl"))
    a = ap.parse_args()
    stores = [s for s in a.stores.split(",") if s != "rattle" or a.rattle]
    totals = {}
    with open(a.out, "w", encoding="utf-8") as out:
        for store in stores:
            rng = random.Random(a.seed)            # the same faults and sizes for every store
            counts = {}
            for _ in range(a.trials):
                r = trial(store, a.rattle, rng, a.timeout)
                out.write(json.dumps(r) + "\n")
                counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
            totals[store] = counts
            print(store, counts, flush=True)
    print(json.dumps(totals))


if __name__ == "__main__":
    main()
