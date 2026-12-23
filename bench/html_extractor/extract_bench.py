"""Bench for the page extractor on WCXB, the web content extraction benchmark (CC BY 4.0).

Set WCXB to a copy of the benchmark (scripts/fetch_race_data.py gets one); `traf` needs trafilatura installed.

  extract_bench.py ours BINARY SPLIT OUT.json [--limit N]    our service, one page per request, timed per page
  extract_bench.py traf SPLIT OUT.json [--limit N]           trafilatura.extract with its defaults, timed per page
  extract_bench.py score SPLIT RESULTS.json [--per-type]     the benchmark's own word F1 (its evaluate.py)
  extract_bench.py check BINARY                              robustness: odd bytes, cut pages, deep nesting, framing
  extract_bench.py batch SPLIT BINARY [BINARY ...]          the whole split as one stream, pinned to one core,
                                                             5 runs each; times, MB/s and the output's sha256

Every OUT.json holds {file_id: text}; a second file OUT.json.times holds the seconds of every page.
"""

import importlib.util
import json
import os
import random
import statistics
import struct
import subprocess
import sys
import time
from pathlib import Path

WCXB = Path(os.environ.get("WCXB", Path(__file__).resolve().parents[2] / "work" / "wcxb"))


def pages(split, limit=None):
    """(file_id, html bytes) for the pages that have a ground-truth file, in file order."""
    gt = WCXB / split / "ground-truth"
    html = WCXB / split / "html"
    ids = sorted(p.stem for p in gt.glob("*.json"))
    out = []
    for i in ids:
        f = html / f"{i}.html"
        if f.exists():
            out.append((i, f.read_bytes()))
    return out[:limit] if limit else out


class Service:
    """Our extractor as a child process: one framed request, one framed reply."""

    def __init__(self, binary):
        self.p = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def ask(self, body):
        self.p.stdin.write(struct.pack("<Q", len(body)) + body)
        self.p.stdin.flush()
        head = self.p.stdout.read(8)
        if len(head) < 8:
            raise RuntimeError("the service closed its output")
        (n,) = struct.unpack("<Q", head)
        reply = self.p.stdout.read(n)
        if len(reply) < n:
            raise RuntimeError("short reply")
        return reply

    def close(self):
        self.p.stdin.close()
        rest = self.p.stdout.read()
        return self.p.wait(), rest


def summary(times):
    t = sorted(times)
    return {
        "pages": len(t),
        "total_s": round(sum(t), 4),
        "mean_ms": round(1000 * statistics.mean(t), 4),
        "median_ms": round(1000 * statistics.median(t), 4),
        "p95_ms": round(1000 * t[int(0.95 * (len(t) - 1))], 4),
        "max_ms": round(1000 * t[-1], 4),
    }


def run_ours(binary, split, out, limit=None):
    svc = Service(binary)
    texts, times = {}, []
    for fid, html in pages(split, limit):
        t0 = time.perf_counter()
        reply = svc.ask(html)
        times.append(time.perf_counter() - t0)
        if reply[:1] != b"T":
            raise RuntimeError(f"page {fid}: reply {reply[:1]!r}")
        texts[fid] = reply[1:].decode("utf-8", errors="replace")
    code, rest = svc.close()
    Path(out).write_text(json.dumps(texts), encoding="utf-8")
    Path(out + ".times").write_text(json.dumps(times), encoding="utf-8")
    print(json.dumps({"arm": "ours", "exit": code, "leftover": len(rest), **summary(times)}))


def run_traf(split, out, limit=None):
    import trafilatura

    texts, times = {}, []
    for fid, html in pages(split, limit):
        t0 = time.perf_counter()
        text = trafilatura.extract(html)
        times.append(time.perf_counter() - t0)
        texts[fid] = text or ""
    Path(out).write_text(json.dumps(texts), encoding="utf-8")
    Path(out + ".times").write_text(json.dumps(times), encoding="utf-8")
    print(json.dumps({"arm": "trafilatura", "version": trafilatura.__version__, **summary(times)}))


def score(split, results, per_type):
    spec = importlib.util.spec_from_file_location("wcxb_evaluate", WCXB / "evaluate.py")
    ev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ev)
    gt = ev.load_ground_truth(split)
    preds = json.loads(Path(results).read_text(encoding="utf-8"))
    rows = ev.evaluate_results(gt, preds, per_type=per_type)
    n = len(rows)
    print(json.dumps({"results": results, "pages": n,
                      "f1": round(sum(r["f1"] for r in rows) / n, 4),
                      "precision": round(sum(r["precision"] for r in rows) / n, 4),
                      "recall": round(sum(r["recall"] for r in rows) / n, 4)}))


def check(binary):
    """Odd inputs: every one must get a framed `T` reply, and the service must end cleanly."""
    rng = random.Random(0)
    real = [h for _, h in pages("dev", 60)]
    cases = [b"", b"<", b"<<<<", b"&", b"&#", b"&#x", b"&#99999999999;", b"&#xD800;", b"<!--", b"<!--x",
             b"<script>", b"<script>x</scr", b"<a href='x>", b"<div class=\"nav", b"</a></a></div>",
             b"<p>" * 5000 + b"x", b"<div>" * 3000, b"</div>" * 3000, b"\x00\xff\xfe" * 1000,
             b"<title>t</title><p>" + b"word " * 20000]
    for _ in range(300):
        cases.append(bytes(rng.randrange(256) for _ in range(rng.randrange(1, 2000))))
    for h in real:
        cut = rng.randrange(len(h) + 1)
        cases.append(h[:cut])
        b = bytearray(h)
        for _ in range(20):
            if b:
                b[rng.randrange(len(b))] = rng.randrange(256)
        cases.append(bytes(b))
    svc = Service(binary)
    for c in cases:
        r = svc.ask(c)
        if r[:1] != b"T":
            raise SystemExit(f"bad reply {r[:1]!r}")
    code, rest = svc.close()
    if code != 0 or rest:
        raise SystemExit(f"exit {code}, {len(rest)} bytes left")
    # A request length past the cap gets `B` and exit 1
    p = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    o, _ = p.communicate(struct.pack("<Q", 1 << 40))
    big = (o == struct.pack("<Q", 1) + b"B" and p.returncode == 1)
    # A cut request: exit 1, no reply
    p = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    o, _ = p.communicate(struct.pack("<Q", 100) + b"abc")
    cut = (o == b"" and p.returncode == 1)
    print(json.dumps({"cases": len(cases), "all_T": True, "over_cap_B": big, "cut_request_exit1": cut}))
    if not (big and cut):
        raise SystemExit(1)


def batch(split, binaries, repeats=5):
    """Every page of a split as one framed stream through each binary, pinned to core 2: wall seconds and MB/s."""
    import hashlib
    out_dir = Path(__file__).resolve().parents[2] / "work"
    out_dir.mkdir(exist_ok=True)
    data = bytearray()
    for _, h in pages(split):
        data += struct.pack("<Q", len(h)) + h
    inp = out_dir / f"{split}_in.bin"
    inp.write_bytes(bytes(data))
    for b in binaries:
        times, digest = [], None
        out = out_dir / f"{Path(b).name}_{split}_out.bin"
        for _ in range(repeats):
            with open(inp, "rb") as fi, open(out, "wb") as fo:
                t0 = time.perf_counter()
                code = subprocess.run(["taskset", "-c", "2", b], stdin=fi, stdout=fo).returncode
                times.append(time.perf_counter() - t0)
            if code != 0:
                raise SystemExit(f"{b} exited {code}")
            d = hashlib.sha256(out.read_bytes()).hexdigest()
            if digest not in (None, d):
                raise SystemExit(f"{b}: output changed between runs")
            digest = d
        med = statistics.median(times)
        print(json.dumps({"binary": b, "split": split, "input_mb": round(len(data) / 1e6, 2), "runs": repeats,
                          "median_s": round(med, 4), "min_s": round(min(times), 4), "max_s": round(max(times), 4),
                          "mb_per_s": round(len(data) / 1e6 / med, 1), "output_sha256": digest[:16]}))


def main():
    a = sys.argv[1:]
    limit = None
    if "--limit" in a:
        i = a.index("--limit")
        limit = int(a[i + 1])
        del a[i:i + 2]
    if a[0] == "ours":
        run_ours(a[1], a[2], a[3], limit)
    elif a[0] == "traf":
        run_traf(a[1], a[2], limit)
    elif a[0] == "score":
        score(a[1], a[2], "--per-type" in a)
    elif a[0] == "check":
        check(a[1])
    elif a[0] == "batch":
        batch(a[1], a[2:])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
