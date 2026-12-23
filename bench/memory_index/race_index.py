"""Race of the keyword memory: add one note, then ask (predictions/predictions_d3.md, P16).

    python3 race_index.py BINARY [--seed 3] [--sizes 10000,100000] [--out FILE]

An agent's memory grows while it works, so the time that counts is adding a note and then finding the best ten for a
question, with that note already searchable. The notes are generated: 8 to 40 words each, words drawn with Zipf's law
from 30,000. The arms:
    ours   the index service, over TCP
    fts5   SQLite's FTS5 in memory, `ORDER BY rank LIMIT 10` (its own BM25)
    bm25s  the bm25s library; it has no way to add one note, so it indexes the whole list again (the tokens of the
           earlier notes are kept, so only the new note is split into words)
Measured: the median time for one note and one question together. Ours must also give exactly the brute-force ranking
of its own scores for a sample of the questions.
"""
from __future__ import annotations

import argparse
import itertools
import json
import random
import sqlite3
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from index_bench import Client, Reference, encode, start  # noqa: E402

LETTERS = "abcdefghijklmnopqrstuvwxyz"


class Notes:
    """Generated notes and questions over a fixed vocabulary, word k drawn with weight 1 / (k + 1)."""

    def __init__(self, seed: int):
        self.r = random.Random(seed)
        words: set[str] = set()
        while len(words) < 30_000:
            words.add("".join(self.r.choice(LETTERS) for _ in range(self.r.randint(3, 9))))
        self.words = sorted(words)
        self.r.shuffle(self.words)
        self.weights = list(itertools.accumulate(1 / (k + 1) for k in range(len(self.words))))

    def note(self) -> str:
        return " ".join(self.r.choices(self.words, cum_weights=self.weights, k=self.r.randint(8, 40)))

    def question(self) -> str:
        """Two everyday words and two rarer ones."""
        return " ".join([self.words[self.r.randint(20, 400)] for _ in range(2)]
                        + [self.words[self.r.randint(400, 8000)] for _ in range(2)])


def ms(times: list[float]) -> dict:
    s = sorted(times)
    return {"runs": len(s), "median_ms": round(statistics.median(s) * 1000, 3),
            "p99_ms": round(s[int(0.99 * (len(s) - 1))] * 1000, 3)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("binary")
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--sizes", default="10000,100000")
    ap.add_argument("--pairs", type=int, default=200)
    ap.add_argument("--bm25s-pairs", type=int, default=5)
    ap.add_argument("--port", type=int, default=7990)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    import bm25s
    result: dict = {"seed": a.seed, "sqlite": sqlite3.sqlite_version, "bm25s": bm25s.__version__, "sizes": {}}
    for k, size in enumerate(int(s) for s in a.sizes.split(",")):
        gen = Notes(a.seed + k)
        notes = [gen.note() for _ in range(size)]
        pairs = [(gen.note(), gen.question()) for _ in range(a.pairs)]
        row: dict = {}

        proc = start(a.binary, a.port + k, 2, size + 10_000)
        try:
            c = Client(a.port + k)
            t0 = time.perf_counter()
            for n in notes:
                c.ask(b"A " + n.encode())
            row["ours_load_s"] = round(time.perf_counter() - t0, 2)
            times, asks, answers = [], [], []
            for n, q in pairs:
                t0 = time.perf_counter()
                c.ask(b"A " + n.encode())
                t1 = time.perf_counter()
                answers.append(c.ask(b"Q 10 " + q.encode()))
                t2 = time.perf_counter()
                times.append(t2 - t0)
                asks.append(t2 - t1)
            c.close()
        finally:
            proc.kill()
            proc.wait()
        row["ours"] = ms(times) | {"question_alone_median_ms": round(statistics.median(asks) * 1000, 3)}
        ref = Reference()
        for n in notes:
            ref.add(n.encode())
        wrong = checked = 0
        for i, (n, q) in enumerate(pairs):
            ref.add(n.encode())
            if i % (a.pairs // 20) == 0:
                checked += 1
                wrong += answers[i] != encode(ref.query(q.encode(), 10))
        row["ours_against_brute_force"] = {"questions": checked, "different": wrong}

        db = sqlite3.connect(":memory:")
        db.execute("CREATE VIRTUAL TABLE notes USING fts5(body)")
        t0 = time.perf_counter()
        db.executemany("INSERT INTO notes (body) VALUES (?)", ((n,) for n in notes))
        db.commit()
        row["fts5_load_s"] = round(time.perf_counter() - t0, 2)
        times = []
        for n, q in pairs:
            t0 = time.perf_counter()
            db.execute("INSERT INTO notes (body) VALUES (?)", (n,))
            db.commit()
            got = db.execute("SELECT rowid FROM notes WHERE notes MATCH ? ORDER BY rank LIMIT 10",
                             (" OR ".join(q.split()),)).fetchall()
            times.append(time.perf_counter() - t0)
            assert got
        db.close()
        row["fts5"] = ms(times)

        tokens = [n.split() for n in notes]
        times = []
        for n, q in pairs[:a.bm25s_pairs]:
            t0 = time.perf_counter()
            tokens.append(n.split())
            engine = bm25s.BM25(method="lucene", k1=1.2, b=0.75)
            engine.index(tokens, show_progress=False)
            engine.retrieve([q.split()], k=10, show_progress=False)
            times.append(time.perf_counter() - t0)
        row["bm25s"] = ms(times)
        result["sizes"][size] = row
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
