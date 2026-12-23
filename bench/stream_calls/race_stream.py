"""Race of the streaming parser (predictions/predictions_d3.md, P8).

    python3 race_stream.py BINARY [--seed 3] [--out FILE]

Three ways to find the tool calls in a model's answer as it streams, each a process that reads the text and writes the
same events (`stream_bench.py`):
    wait     reads to the end, then parses once (`wait_for_end.py`)
    reparse  after every piece, parses the whole text so far again (`reparse.py`), as streaming parsers in Python
             serving code commonly do
    ours     the parser service
Part 1, how early: 60 generated answers with one, two or three calls (20 each) arrive 4 bytes at a time, one piece
every 20 ms (about 50 tokens a second). Measured: when each arm reports the first call, against the end of the answer.
Part 2, the work: the processor time each parser spends on one answer of 4 KB and one of 40 KB, 4 bytes at a time.
Before both, every arm's events must equal the batch reference's on 300 generated streams, cut at random points.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import statistics
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from stream_bench import command, reference, run, stream  # noqa: E402

PIECE, GAP_S = 4, 0.020
WORDS = ("the file config parser test module value result path return import class check update error line "
         "handler request token cache index build script format list").split()


def prose(r: random.Random, size: int) -> bytes:
    out = []
    while sum(len(w) + 1 for w in out) < size:
        out.append(r.choice(WORDS))
    return " ".join(out).encode()[:size]


def call(r: random.Random, size: int) -> bytes:
    name = r.choice(["bash", "read_file", "edit", "search"])
    return (b"<tool_call>\n<function=%s>\n<parameter=text>\n%s\n</parameter>\n</function>\n</tool_call>"
            % (name.encode(), prose(r, size)))


def answer(r: random.Random, calls: int) -> bytes:
    """A short sentence, then the calls, with arguments of 40 to 600 bytes."""
    return prose(r, r.randint(40, 200)) + b"\n\n" + b"\n".join(call(r, r.randint(40, 600)) for _ in range(calls))


def paced(binary: str, text: bytes) -> dict:
    """When the first call's event arrives, and when the text ends, in seconds from the first piece."""
    p = subprocess.Popen(command(binary), stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
    first: list[float] = []

    def read():
        while True:
            tag = p.stdout.read(1)
            if not tag:
                return
            if tag == b"C":
                if not first:
                    first.append(time.perf_counter())
                head = p.stdout.read(40)
                p.stdout.read(33 * struct.unpack_from("<Q", head, 32)[0])
            elif tag == b"X":
                p.stdout.read(16)
            else:
                p.stdout.read(9)

    t = threading.Thread(target=read)
    t.start()
    time.sleep(0.5)                                  # the process is up before the first piece
    p.stdin.write(b"N")
    ready_at = text.find(b"</function>") + len(b"</function>")
    t0 = time.perf_counter()
    whole = None
    for k, i in enumerate(range(0, len(text), PIECE)):
        due = t0 + k * GAP_S
        delay = due - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        p.stdin.write(text[i:i + PIECE])
        if whole is None and i + PIECE >= ready_at:
            whole = time.perf_counter()              # the first call's last byte has been written
    end = time.perf_counter()
    p.stdin.close()
    t.join()
    p.wait()
    return {"first_call_s": first[0] - t0, "end_s": end - t0, "lag_ms": (first[0] - whole) * 1000}


def work(binary: str, text: bytes) -> float:
    """Processor milliseconds (user and system) the parser spends on one answer, fed piece by piece."""
    p = subprocess.Popen(command(binary), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, bufsize=0)
    p.stdin.write(b"N")
    t0 = time.perf_counter()
    for k, i in enumerate(range(0, len(text), PIECE)):
        delay = t0 + k * 0.001 - time.perf_counter()     # a piece a millisecond, so no arm can skip pieces
        if delay > 0:
            time.sleep(delay)
        p.stdin.write(text[i:i + PIECE])
    p.stdin.close()
    _, _, usage = os.wait4(p.pid, 0)
    p.returncode = 0
    return (usage.ru_utime + usage.ru_stime) * 1000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("binary")
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--jobs", type=int, default=12)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    arms = {"wait": str(HERE / "wait_for_end.py"), "reparse": str(HERE / "reparse.py"), "ours": a.binary}
    r = random.Random(a.seed)
    result: dict = {"seed": a.seed, "piece_bytes": PIECE, "piece_every_ms": GAP_S * 1000}

    streams = [stream(r) for _ in range(300)]
    cuts = [sorted(r.sample(range(1, len(s)), min(len(s) - 1, 6))) if len(s) > 1 else [] for s, _ in streams]
    for name, binary in arms.items():
        with ThreadPoolExecutor(a.jobs) as pool:
            same = list(pool.map(lambda k: run(binary, streams[k][0], streams[k][1], cuts[k])
                                 == reference(*streams[k]), range(len(streams))))
        result[name] = {"streams_equal_to_reference": sum(same), "streams": len(same)}

    answers = [(n, answer(r, n)) for n in (1, 2, 3) for _ in range(20)]
    for name, binary in arms.items():
        with ThreadPoolExecutor(a.jobs) as pool:
            rows = list(pool.map(lambda x: paced(binary, x[1]), answers))
        for n in (1, 2, 3):
            some = [row for (k, _), row in zip(answers, rows) if k == n]
            result[name][f"{n}_calls"] = {
                "first_call_median_s": round(statistics.median(x["first_call_s"] for x in some), 2),
                "end_median_s": round(statistics.median(x["end_s"] for x in some), 2),
                "share_of_answer_still_to_come": round(statistics.median(
                    1 - x["first_call_s"] / x["end_s"] for x in some), 3)}
        if name != "wait":
            lags = sorted(x["lag_ms"] for x in rows)
            result[name]["lag_after_last_byte_ms"] = {"median": round(statistics.median(lags), 3),
                                                      "worst": round(lags[-1], 3)}
    result["answer_bytes_median"] = {n: statistics.median(len(t) for k, t in answers if k == n) for n in (1, 2, 3)}

    empty = {name: statistics.median(work(binary, b"") for _ in range(5)) for name, binary in arms.items()}
    for size in (4_000, 40_000):
        text = b"Writing the file.\n\n" + call(r, size)
        for name, binary in arms.items():
            got = [work(binary, text) for _ in range(3)]
            result[name][f"cpu_ms_{size}_bytes"] = round(statistics.median(got) - empty[name], 2)
    result["cpu_ms_start_only"] = {k: round(v, 2) for k, v in empty.items()}
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
