"""Race of the checkpoint store through simulated power cuts (predictions/predictions_d3.md, P17).

    python3 race_store.py cuts --rattle BINARY [--trials 1000] [--jobs 24] [--seed 3] [--out FILE]
    python3 race_store.py saves --rattle BINARY [--runs 200] [--out FILE]

`cuts` runs the trials of `crash_bench.py` many at a time, each worker with its own LazyFS mount, root folder and
fault pipe. A trial puts the old checkpoint in the root folder, mounts LazyFS over it, arms one fault, lets one store
save a new checkpoint, cuts the power (LazyFS stops at the fault, or its cache is thrown away after the store ends)
and then reads `state` from the root folder, which holds only what was synced. Verdicts:
    consistent  the store said "saved" and `state` is the new one, or it did not and `state` is the old or the new one
    lost        the store said "saved" but `state` is the old one
    torn        `state` is missing or holds anything else
Every store meets the same faults and sizes. What LazyFS cannot show: it passes a rename straight to the disk below,
so a rename that was never synced is not lost here, and the last step of the safe order is not tested by it.
`saves` times whole saves on the machine's own disk, process start included, one store after another.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from crash_bench import FAULTS, LAZY, PY_STORES, WORK  # noqa: E402

STORES = ["rattle", "p_full", "t_nosync", "t_filesync"]


class Mount:
    """One worker's LazyFS: its own mount point, root folder, fault pipe and settings."""

    def __init__(self, base: Path):
        self.mnt, self.root, self.fifo, self.cfg = base / "lazyfs.mnt", base / "root", base / "faults.fifo", base / "c.toml"
        for p in (self.mnt, self.root):
            p.mkdir(parents=True, exist_ok=True)
        text = (LAZY / "config" / "default.toml").read_text()
        text, n = re.subn(r'(?m)^fifo_path\s*=.*$', f'fifo_path="{self.fifo}"', text)
        if n != 1:
            raise RuntimeError("no single fifo_path in LazyFS's settings")
        self.cfg.write_text(re.sub(r'(?m)^custom_size\s*=.*$', 'custom_size="64mb"', text))

    def down(self) -> None:
        subprocess.run(["fusermount3", "-uz", str(self.mnt)], capture_output=True)

    def up(self) -> None:
        self.down()
        if self.fifo.exists():
            self.fifo.unlink()
        subprocess.run(["./scripts/mount-lazyfs.sh", "-c", str(self.cfg), "-m", str(self.mnt), "-r", str(self.root), "-s"],
                       cwd=LAZY, capture_output=True, check=True)
        for _ in range(200):
            if self.alive():
                return
            time.sleep(0.05)
        raise RuntimeError("LazyFS did not mount")

    def alive(self) -> bool:
        """Mounted, with a LazyFS that reads its fault pipe."""
        if not os.path.ismount(self.mnt):
            return False
        try:
            os.close(os.open(self.fifo, os.O_WRONLY | os.O_NONBLOCK))
            return True
        except OSError:
            return False

    def tell(self, command: str) -> bool:
        try:
            fd = os.open(self.fifo, os.O_WRONLY | os.O_NONBLOCK)
        except OSError:
            return False
        os.write(fd, command.encode() + b"\n")
        os.close(fd)
        return True


def trial(mount: Mount, store: str, rattle: str, seed: int) -> dict:
    r = random.Random(seed)
    old = b"old checkpoint\n" * r.randint(1, 4000)
    new = b"NEW checkpoint " + str(r.random()).encode() + b"\n" * r.randint(1, 4000)
    op, timing, frm, to = r.choice(FAULTS)
    mount.down()
    for p in mount.root.iterdir():
        p.unlink()
    (mount.root / "state").write_bytes(old)
    mount.up()
    if op is not None:
        command = f"lazyfs::crash::timing={timing}::op={op}::from_rgx={frm}" + (f"::to_rgx={to}" if to else "")
        mount.tell(command)
        time.sleep(0.1)
    cmd = [rattle] if store == "rattle" else [sys.executable, "-c", PY_STORES[store]]
    try:
        code = subprocess.run(cmd, input=new, cwd=mount.mnt, capture_output=True, timeout=20).returncode
    except subprocess.TimeoutExpired:
        code = -999
    fired = not mount.alive()
    if not fired:
        mount.tell("lazyfs::clear-cache")
        time.sleep(0.3)
    mount.down()
    state = mount.root / "state"
    got = state.read_bytes() if state.exists() else None
    held = "new" if got == new else "old" if got == old else "missing" if got is None else f"other ({len(got)} bytes)"
    saved = code == 0
    verdict = "torn" if held.startswith(("missing", "other")) else "lost" if saved and held == "old" else "consistent"
    return {"store": store, "seed": seed, "fault": [op, timing, frm, to], "fault_fired": fired, "said_saved": saved,
            "code": code, "holds": held, "verdict": verdict}


def worker(args) -> list[dict]:
    k, rattle, jobs = args
    mount = Mount(Path(tempfile.mkdtemp(prefix=f"race_store_{k}_")))
    try:
        return [trial(mount, store, rattle, seed) for store, seed in jobs]
    finally:
        mount.down()


def cuts(a) -> dict:
    work = [(store, a.seed * 10 ** 6 + i) for i in range(a.trials) for store in a.stores.split(",")]
    parts = [(k, a.rattle, work[k::a.jobs]) for k in range(a.jobs)]
    with ProcessPoolExecutor(a.jobs) as pool:
        rows = [row for part in pool.map(worker, parts) for row in part]
    if a.out:
        Path(a.out).with_suffix(".jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8",
                                                     newline="\n")
    result = {"trials_each": a.trials, "seed": a.seed, "stores": {}}
    for store in a.stores.split(","):
        mine = [r for r in rows if r["store"] == store]
        row = {v: sum(r["verdict"] == v for r in mine) for v in ("consistent", "lost", "torn")}
        row["cut_during_the_save"] = sum(r["fault_fired"] for r in mine)
        row["said_saved"] = sum(r["said_saved"] for r in mine)
        by_fault: dict[str, dict[str, int]] = {}
        for r in mine:
            name = f"{r['fault'][1]} {r['fault'][0] or 'the save'}" + (" of the folder" if r["fault"][2] == "lazyfs.mnt" else "")
            by_fault.setdefault(name, {}).setdefault(r["verdict"], 0)
            by_fault[name][r["verdict"]] += 1
        result["stores"][store] = row | {"by_cut": by_fault}
    return result


def saves(a) -> dict:
    result: dict = {"runs": a.runs, "bytes": 32_768, "ms_with_process_start": {}}
    WORK.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="race_saves_", dir=WORK))
    data = b"x" * 32_768
    for store in STORES:
        cmd = [a.rattle] if store == "rattle" else [sys.executable, "-I", "-S", "-c", PY_STORES[store]]
        times = []
        for _ in range(a.runs):
            t0 = time.perf_counter()
            subprocess.run(cmd, input=data, cwd=folder, capture_output=True, check=True)
            times.append((time.perf_counter() - t0) * 1000)
        result["ms_with_process_start"][store] = round(statistics.median(times), 2)
    result["same_steps_in_one_python_process_ms"] = {}
    for store in ("p_full", "t_nosync", "t_filesync"):
        code = ("import time,statistics,io,sys\nclass S:\n buffer=io.BytesIO()\n"
                f"code=compile({PY_STORES[store]!r},'s','exec')\nout=[]\ndata=b'x'*32768\n"
                f"for _ in range({a.runs}):\n S.buffer=io.BytesIO(data)\n sys.stdin=S\n t=time.perf_counter()\n"
                " exec(code,{})\n out.append((time.perf_counter()-t)*1000)\nprint(statistics.median(out))")
        got = subprocess.run([sys.executable, "-c", code], cwd=folder, capture_output=True, text=True, check=True)
        result["same_steps_in_one_python_process_ms"][store] = round(float(got.stdout), 3)
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["cuts", "saves"])
    ap.add_argument("--rattle", required=True)
    ap.add_argument("--trials", type=int, default=1000)
    ap.add_argument("--jobs", type=int, default=24)
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--runs", type=int, default=200)
    ap.add_argument("--stores", default=",".join(STORES))
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    a.rattle = str(Path(a.rattle).resolve())
    result = cuts(a) if a.cmd == "cuts" else saves(a)
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
