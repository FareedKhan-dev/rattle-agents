"""Behaviour bench for the grammar masks: the binary's masks against the reference (`mask_ref.py`), over
Qwen3.5's real vocabulary, read from the same table file the binary reads on descriptor 3.

    python3 -I mask_bench.py check BINARY TABLES [--seed N] [--width W]
    python3 -I mask_bench.py time BINARY TABLES [--seed N] [--width W]

check:
1. `A` on generated outputs and their mutations: the binary's answer against the reference automaton, and the
   reference automaton against the regular-expression acceptor;
2. `M` at sampled prefixes: the binary's mask against the reference's fast mask over the real vocabulary, and against
   the mask that walks every token at a few of them;
3. refusals: schemas out of order or with `>` in a name, a text that starts no output, a width past the cap, an empty
   request and an unknown letter;
4. a request length past the cap gets the framed `B`, and the binary exits 1.
time: masks per second for string-value states and for the other states (timings for development, not the race).
"""

import random
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mask_ref as R  # noqa: E402

MAX_WIDTH = 16777216
MAX_REQUEST = 268435456
WIDTH = 248320  # Qwen3.5's logits


def read_tables(path):
    """Every ordinary token's bytes, and the added tokens by text, from the QTK1 file (`crates/bpe/build_tables.py`)."""
    data = Path(path).read_bytes()
    assert data[:4] == b"QTK1", "not a table file"
    at = 4

    def u32():
        nonlocal at
        v = struct.unpack_from("<I", data, at)[0]
        at += 4
        return v

    n_vocab = u32()
    at += 4 * 256
    n_merges = u32()
    at += 12 * n_merges
    added = {}
    for _ in range(u32()):
        i = u32()
        n = u32()
        added[data[at:at + n]] = i
        at += n
    vocab = []
    for _ in range(n_vocab):
        n = u32()
        vocab.append(data[at:at + n])
        at += n
    return vocab, added


class Service:
    def __init__(self, binary, tables):
        self.p = subprocess.Popen(["bash", "-c", 'exec "$0" 3< "$1"', binary, tables],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def _read(self, n):
        out = bytearray()
        while len(out) < n:
            chunk = self.p.stdout.read(n - len(out))
            if not chunk:
                raise RuntimeError("the service closed its output")
            out += chunk
        return bytes(out)

    def ask_many(self, payloads):
        def send():
            for p in payloads:
                self.p.stdin.write(struct.pack("<Q", len(p)) + p)
            self.p.stdin.flush()
        th = threading.Thread(target=send)
        th.start()
        replies = []
        for _ in payloads:
            n = struct.unpack("<Q", self._read(8))[0]
            replies.append(self._read(n))
        th.join()
        return replies

    def close(self):
        self.p.stdin.close()
        code = self.p.wait(timeout=60)
        return code, self.p.stdout.read()


def m_request(width, schema, text):
    return b"M" + struct.pack("<Q", width) + struct.pack("<Q", len(schema)) + schema + text


def a_request(schema, text):
    return b"A" + struct.pack("<Q", len(schema)) + schema + text


def bits(mask):
    return {8 * k + j for k, b in enumerate(mask) if b for j in range(8) if b >> j & 1}


class Reference:
    """The fast mask of `mask_ref`, with the buckets and the closing list built once for the real vocabulary."""

    def __init__(self, vocab, added, width):
        self.vocab = vocab
        self.width = width
        far = width + 1000
        self.added = {"open": added.get(b"<tool_call>", far), "close": added.get(b"</tool_call>", far),
                      "stop_a": added.get(b"<|im_end|>", far), "stop_b": added.get(b"<|endoftext|>", far)}
        self.buckets = {}
        for i, tok in enumerate(vocab):
            if tok:
                self.buckets.setdefault(tok[0], []).append(i)
        self.closing = [i for i, tok in enumerate(vocab) if tok and (b">" in tok or b"=" in tok)]
        self.empty = sum(1 for tok in vocab if not tok)

    def fast(self, g, s):
        out = set()
        if s[0] == R.M_STR:
            out = {i for i, tok in enumerate(self.vocab) if tok}
            for i in self.closing:
                if R.walk(g, s, self.vocab[i])[0] == R.M_DEAD:
                    out.discard(i)
        else:
            for c in range(256):
                if R.step(g, s, c)[0] == R.M_DEAD:
                    continue
                for i in self.buckets.get(c, []):
                    if R.walk(g, s, self.vocab[i])[0] != R.M_DEAD:
                        out.add(i)
            for name, text in (("open", b"<tool_call>"), ("close", b"</tool_call>")):
                if R.walk(g, s, text)[0] != R.M_DEAD:
                    out.add(self.added[name])
        if s[0] == R.M_DONE:
            out.add(self.added["stop_a"])
            out.add(self.added["stop_b"])
        return {i for i in out if i < self.width}

    def slow(self, g, s):
        return {i for i in R.mask_slow(g, self.vocab, self.added, s) if i < self.width}


def mutate(rng, out):
    b = bytearray(out)
    op = rng.random()
    at = rng.randrange(len(b) + 1)
    if op < 0.4 and b:
        del b[min(at, len(b) - 1)]
    elif op < 0.8:
        b[at:at] = bytes([rng.choice(b"<>/\n=xp0-")])
    else:
        b[at:at] = rng.choice(R.PATTERNS)
    return bytes(b)


def check(binary, tables, seed, width):
    vocab, added = read_tables(tables)
    ref = Reference(vocab, added, width)
    print(f"vocabulary {len(vocab)} tokens ({ref.empty} empty), {len(added)} added, {len(ref.closing)} hold > or =")
    rng = random.Random(seed)
    svc = Service(binary, tables)
    problems = 0
    accepts = masks = slow_masks = 0
    for _ in range(20):
        fns, schema = R.make_schema(rng)
        g = R.compile_schema(schema)
        outputs = [R.generate(rng, fns) for _ in range(5)]
        texts = []
        for out in outputs:
            texts.append(out)
            texts += [mutate(rng, out) for _ in range(5)]
        for t, reply in zip(texts, svc.ask_many([a_request(schema, t) for t in texts])):
            st = R.walk(g, R.start(), t)
            want = b"X\x01" if st[0] == R.M_DEAD else b"A" + bytes([1 if st[0] == R.M_DONE else 0])
            accepts += 1
            if reply != want:
                problems += 1
                print("A differs", reply, want, t[:100])
            if (st[0] == R.M_DONE) != R.accepts(fns, t):
                problems += 1
                print("reference and acceptor differ", t[:100])
        prefixes = []
        for out in outputs:
            for cut in sorted(set(rng.randrange(len(out) + 1) for _ in range(3))):
                prefixes.append(out[:cut])
        replies = svc.ask_many([m_request(width, schema, p) for p in prefixes])
        for p, reply in zip(prefixes, replies):
            s = R.walk(g, R.start(), p)
            masks += 1
            if reply[:1] != b"M" or len(reply) != 1 + (width + 7) // 8:
                problems += 1
                print("bad M reply", reply[:8], p[-40:])
                continue
            got = bits(reply[1:])
            want = ref.fast(g, s)
            if got != want:
                problems += 1
                extra, missing = sorted(got - want)[:5], sorted(want - got)[:5]
                print("mask differs", R.M_STR == s[0], "extra", extra, "missing", missing, p[-40:])
            if slow_masks < 6 and rng.random() < 0.1:
                slow_masks += 1
                if ref.slow(g, s) != want:
                    problems += 1
                    print("fast and slow reference masks differ", p[-40:])
    # refusals
    cases = [
        (m_request(width, b"Fb\nFa\n", b""), b"X\x03"),
        (m_request(width, b"Fa>b\n", b""), b"X\x03"),
        (m_request(width, b"Fa\nKs1q\nKs0p\n", b""), b"X\x03"),
        (m_request(width, b"Fa\nKe1m\n", b""), b"X\x03"),
        (m_request(width, b"Fa\n", b"hello"), b"X\x01"),
        (m_request(MAX_WIDTH + 1, b"Fa\n", b""), b"X\x04"),
        (b"", b"X\x02"),
        (b"Q", b"X\x02"),
    ]
    for (req, want), reply in zip(cases, svc.ask_many([c[0] for c in cases])):
        if reply != want:
            problems += 1
            print("refusal differs", req[:20], reply, want)
    code, rest = svc.close()
    if code != 0 or rest:
        problems += 1
        print("exit", code, rest[:20])
    # a length past the cap
    svc = Service(binary, tables)
    svc.p.stdin.write(struct.pack("<Q", MAX_REQUEST + 1))
    svc.p.stdin.flush()
    n = struct.unpack("<Q", svc._read(8))[0]
    last = svc._read(n)
    code, _ = svc.close()
    if last != b"B" or code != 1:
        problems += 1
        print("cap", last, code)
    print(f"seed {seed}: {accepts} A requests, {masks} masks ({slow_masks} also by walking every token), "
          f"{len(cases)} refusals, problems {problems}")
    return problems


def timing(binary, tables, seed, width):
    rng = random.Random(seed)
    svc = Service(binary, tables)
    by_kind = {"string": [], "other": []}
    for _ in range(10):
        fns, schema = R.make_schema(rng)
        g = R.compile_schema(schema)
        out = R.generate(rng, fns)
        for cut in range(0, len(out) + 1, max(1, len(out) // 40)):
            kind = "string" if R.walk(g, R.start(), out[:cut])[0] == R.M_STR else "other"
            by_kind[kind].append(m_request(width, schema, out[:cut]))
    for kind, reqs in by_kind.items():
        if not reqs:
            continue
        svc.ask_many(reqs[:5])
        t0 = time.perf_counter()
        for _ in range(3):
            svc.ask_many(reqs)
        dt = (time.perf_counter() - t0) / (3 * len(reqs))
        print(f"{kind}: {len(reqs)} masks, {dt * 1e6:.1f} us a mask (round trip, one request at a time per batch)")
    svc.close()


if __name__ == "__main__":
    a = sys.argv[1:]
    if len(a) < 3 or a[0] not in ("check", "time"):
        print(__doc__)
        sys.exit(2)
    seed = int(a[a.index("--seed") + 1]) if "--seed" in a else 0
    width = int(a[a.index("--width") + 1]) if "--width" in a else WIDTH
    if a[0] == "check":
        sys.exit(1 if check(a[1], a[2], seed, width) else 0)
    timing(a[1], a[2], seed, width)
