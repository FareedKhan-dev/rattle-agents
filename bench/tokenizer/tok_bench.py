"""Behaviour checks and timing for the tokenizer (bench/tokenizer/tok_bench.py).

The reference is Hugging Face's `tokenizers` reading Qwen3.5's own tokenizer.json:
- `E` with added tokens split out: `Tokenizer.encode(text).ids`;
- `E` as plain text: the same tokenizer with its added tokens taken out of the file;
- `N`: the length of the same ids;
- `D`: each token's bytes, through the byte-level alphabet (added tokens: their text); and decoding the service's
  ids of a text gives what decoding Hugging Face's ids gives (NFC runs on each stretch between added tokens);
- `A`: after every append, the ids the client holds (the kept ones, then the new ones) equal the encode of the
  session's whole text, and the session's count is their number.

Texts: pieces of the vocabulary glued together, windows of source and documentation files, chat transcripts with
the template's markers, scripts and marks from many blocks of Unicode, whitespace of every kind, contractions,
mutations of all of these, a few long texts, invalid UTF-8, and malformed requests.

Usage (tokenizers must be installed):
  python -I tok_bench.py check BINARY TABLES TOKENIZER_JSON --seed 0 [--texts 3000] [--sessions 80]
  python -I tok_bench.py stream TOKENIZER_JSON OUT --seed 0      (a request stream for strace)
"""
import argparse
import glob
import json
import os
import random
import struct
import subprocess
import sys
import threading
from pathlib import Path

from tokenizers import Tokenizer

# folders whose text files give the windows of source and documentation: this repository and Python's packages
ROOTS = [str(Path(__file__).resolve().parents[2]), str(Path(json.__file__).resolve().parents[1])]


def bytes_to_unicode():
    """The byte-level alphabet of GPT-2 and Qwen: each byte's character."""
    bs = list(range(ord("!"), ord("~") + 1)) + list(range(ord("\xa1"), ord("\xac") + 1)) + list(
        range(ord("\xae"), ord("\xff") + 1))
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return dict(zip(bs, (chr(c) for c in cs)))


BYTE_OF = {c: b for b, c in bytes_to_unicode().items()}


class Reference:
    def __init__(self, path):
        self.full = Tokenizer.from_file(path)
        data = json.load(open(path, encoding="utf-8"))
        self.added = {a["id"]: a["content"] for a in data["added_tokens"]}
        data["added_tokens"] = []
        self.plain = Tokenizer.from_str(json.dumps(data))
        self.vocab = self.full.get_vocab(with_added_tokens=False)
        self.token_text = {i: s for s, i in self.vocab.items()}
        self.n_ids = max(max(self.token_text), max(self.added)) + 1

    def encode(self, text, added):
        return (self.full if added else self.plain).encode(text, add_special_tokens=False).ids

    def token_bytes(self, i):
        if i in self.added:
            return self.added[i].encode("utf-8")
        if i in self.token_text:
            return bytes(BYTE_OF[c] for c in self.token_text[i])
        return None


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
        """Sends every request (from a thread, so a full pipe cannot block both sides) and reads every reply."""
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

    def ask(self, payload):
        return self.ask_many([payload])[0]

    def close(self):
        self.p.stdin.close()
        code = self.p.wait(timeout=60)
        rest = self.p.stdout.read()
        return code, rest


def ids_of(reply):
    """The ids of an `I` reply."""
    n = struct.unpack("<Q", reply[1:9])[0]
    assert len(reply) == 9 + 4 * n, "length"
    return list(struct.unpack(f"<{n}I", reply[9:]))


# ---- texts ----

BLOCKS = [
    (0x20, 0x7E), (0xA0, 0xFF), (0x100, 0x17F), (0x180, 0x24F), (0x250, 0x2AF), (0x2B0, 0x2FF), (0x300, 0x36F),
    (0x370, 0x3FF), (0x400, 0x4FF), (0x530, 0x58F), (0x590, 0x5FF), (0x600, 0x6FF), (0x900, 0x97F),
    (0x980, 0x9FF), (0xE00, 0xE7F), (0x10A0, 0x10FF), (0x1100, 0x11FF), (0x1AB0, 0x1AFF), (0x1E00, 0x1EFF),
    (0x2000, 0x206F), (0x2070, 0x209F), (0x20A0, 0x20CF), (0x20D0, 0x20FF), (0x2100, 0x214F), (0x2190, 0x21FF),
    (0x2200, 0x22FF), (0x2460, 0x24FF), (0x2500, 0x257F), (0x3000, 0x303F), (0x3040, 0x30FF), (0x4E00, 0x4F80),
    (0xAC00, 0xAD00), (0xFB00, 0xFB4F), (0xFE00, 0xFE0F), (0xFF00, 0xFFEF), (0x1D400, 0x1D4FF),
    (0x1F300, 0x1F5FF), (0x1F600, 0x1F64F), (0x1F900, 0x1F9FF), (0x20000, 0x20100), (0xE0000, 0xE007F),
]
SPACES = [" ", "  ", "\t", "\n", "\r\n", "\r", "\n\n", " \n", "\u00a0", "\u2003", "\u3000", "\u0085", "\u2028",
          "\u2029", "\x0b", "\x0c", "\u200b", "\ufeff", "\u1680", "\u202f"]
CONTRACTIONS = ["'s", "'S", "'t", "'T", "'re", "'RE", "'Re", "'ve", "'VE", "'m", "'M", "'ll", "'LL", "'lL", "'d",
                "'D", "'\u017f", "'\u017F\u017f", "'r", "'v", "'l", "'", "''s", "'sx", "'llama"]
MARKERS = ["<|im_start|>", "<|im_end|>", "<|endoftext|>", "<tool_call>", "</tool_call>", "<think>", "</think>",
           "<tool_response>", "</tool_response>", "<|vision_start|>", "<|im_start", "im_end|>", "<|im_", "<<|im_end|>",
           "<|im_end|>>", "</think", "<think >", "<|IM_END|>"]
WORDS = ["the", "The", "tokenizer", "Hello", "world", "naïve", "café", "Straße", "über", "smörgåsbord", "日本語",
         "中文", "한국어", "Привет", "مرحبا", "שלום", "नमस्ते", "สวัสดี", "ελληνικά", "x²", "½", "Ⅻ", "١٢٣", "１２３", "e\u0301",
         "a\u0308", "\u1100\u1161\u11a8", "🤖", "👩‍💻", "👍🏽", "🇵🇰", "def", "return", "None", "0.5", "1e-9", "x=1",
         "std::io", "λ", "∪", "≡", "→", "fn", "→_", "__init__", "camelCase", "snake_case", "HTTPServer", "ŉ", "ǅ",
         "\u0130stanbul", "\u212a", "ﬁ", "Ⅸ", "ⓐ", "𝔘", "𝟘", "\U000e0041"]


def random_code_point(rng):
    lo, hi = rng.choice(BLOCKS)
    while True:
        c = rng.randint(lo, hi)
        if not 0xD800 <= c <= 0xDFFF:
            return chr(c)


def vocab_pieces(ref):
    pieces = []
    for i, s in ref.token_text.items():
        b = bytes(BYTE_OF[c] for c in s)
        try:
            pieces.append(b.decode("utf-8"))
        except UnicodeDecodeError:
            pass
    return pieces


def file_windows(rng, count):
    files = []
    for root in ROOTS:
        for ext in ("rt", "md", "antt", "py", "rs", "txt", "json", "toml", "sh", "c", "h"):
            files += glob.glob(f"{root}/**/*.{ext}", recursive=True)
    files.sort()
    rng.shuffle(files)
    out = []
    for path in files:
        if len(out) >= count:
            break
        try:
            text = open(path, encoding="utf-8").read()
        except (UnicodeDecodeError, OSError):
            continue
        if not text:
            continue
        a = rng.randrange(len(text))
        out.append(text[a:a + rng.choice([40, 200, 1000, 4000])])
    return out


def chat(rng, pieces):
    """A transcript in the chat template's shape, with tool calls and thinking."""
    parts = []
    for _ in range(rng.randint(1, 8)):
        role = rng.choice(["system", "user", "assistant", "tool"])
        body = " ".join(rng.choice(WORDS + pieces[:2000]) for _ in range(rng.randint(0, 40)))
        if role == "assistant" and rng.random() < 0.5:
            body = "<think>\n" + body + "\n</think>\n\n" + body
        if role == "assistant" and rng.random() < 0.4:
            body += '\n<tool_call>\n<function=read_file>\n<parameter=path>\nsrc/a.py\n</parameter>\n</function>\n</tool_call>'
        if role == "tool":
            body = "<tool_response>\n" + body + "\n</tool_response>"
        parts.append(f"<|im_start|>{role}\n{body}<|im_end|>\n")
    return "".join(parts)


def mutate(rng, text):
    chars = list(text)
    for _ in range(rng.randint(1, 6)):
        op = rng.randrange(5)
        at = rng.randrange(len(chars) + 1)
        if op == 0:
            chars.insert(at, random_code_point(rng))
        elif op == 1 and chars:
            del chars[min(at, len(chars) - 1)]
        elif op == 2:
            chars.insert(at, rng.choice(SPACES))
        elif op == 3:
            chars.insert(at, rng.choice(CONTRACTIONS + MARKERS))
        elif chars:
            a = rng.randrange(len(chars))
            chars[a:a] = chars[a:a + rng.randint(1, 8)]
    return "".join(chars)


def texts_for(rng, ref, count):
    pieces = vocab_pieces(ref)
    rng.shuffle(pieces)
    windows = file_windows(rng, max(count // 4, 10))
    out = ["", " ", "  ", "\n", "\r\n", " \n ", "a", "1", "12345", "'s", "x'S", "hello world", "  hello", "hello  ",
           "\t\tx", "!!\n\n", " !x", " 1", "a\u0301", "e\u0308\u0301", "\u1100\u1161", "\uac00\u11a8", "日本",
           "\u0085x", "x\u2028y", "\u00a0\u00a0a"]
    out += [w for w in WORDS] + [m for m in MARKERS] + ["x" + c for c in CONTRACTIONS]
    while len(out) < count:
        kind = rng.randrange(8)
        if kind == 0:
            t = "".join(rng.choice(pieces) for _ in range(rng.randint(1, 30)))
        elif kind == 1 and windows:
            t = rng.choice(windows)
        elif kind == 2:
            t = chat(rng, pieces)
        elif kind == 3:
            t = "".join(random_code_point(rng) if rng.random() < 0.7 else rng.choice(SPACES)
                        for _ in range(rng.randint(1, 60)))
        elif kind == 4:
            t = "".join(rng.choice(WORDS + CONTRACTIONS + SPACES + MARKERS) for _ in range(rng.randint(1, 30)))
        elif kind == 5:
            t = "".join(rng.choice(SPACES) for _ in range(rng.randint(1, 12))) + rng.choice(WORDS + ["", "!", "1"])
        else:
            t = mutate(rng, rng.choice(out))
        out.append(t)
    # A few long ones
    out.append("a" * 20000)
    out.append("".join(rng.choice("abcdefghij") for _ in range(30000)))
    out.append(" " * 5000 + "x")
    out.append("1" * 5000)
    out.append(chat(rng, pieces) * 30)
    return out


def splits(rng, text):
    """The text cut at code point boundaries into 1 to 12 chunks (cuts land anywhere, inside markers too)."""
    if not text:
        return [text]
    cuts = sorted(rng.sample(range(1, len(text) + 1), min(len(text), rng.randint(0, 11))))
    chunks, last = [], 0
    for c in cuts + [len(text)]:
        if c > last:
            chunks.append(text[last:c])
            last = c
    return chunks


# ---- checks ----

class Problems:
    def __init__(self):
        self.count = 0
        self.examples = []

    def add(self, what):
        self.count += 1
        if len(self.examples) < 8:
            self.examples.append(what[:400])


def check_texts(svc, ref, texts, problems, tally):
    payloads = []
    for t in texts:
        b = t.encode("utf-8")
        payloads += [b"E\x01" + b, b"E\x00" + b, b"N\x01" + b]
    replies = svc.ask_many(payloads)
    for k, t in enumerate(texts):
        r_added, r_plain, r_count = replies[3 * k:3 * k + 3]
        for added, r in ((True, r_added), (False, r_plain)):
            if r[:1] != b"I":
                problems.add(f"encode added={added} gave {r[:4]!r} for {t!r}")
                continue
            got, want = ids_of(r), ref.encode(t, added)
            tally["encode"] += 1
            if got != want:
                problems.add(f"encode added={added} mismatch for {t!r}: got {got[:20]} want {want[:20]}")
        if r_count[:1] != b"C" or struct.unpack("<Q", r_count[1:9])[0] != len(ref.encode(t, True)):
            problems.add(f"count mismatch for {t!r}")
        tally["count"] += 1
    # Round trip through decode
    payloads = []
    for k, t in enumerate(texts):
        ids = ids_of(replies[3 * k]) if replies[3 * k][:1] == b"I" else []
        payloads.append(b"D" + struct.pack(f"<{len(ids)}I", *ids))
    for t, r in zip(texts, svc.ask_many(payloads)):
        tally["roundtrip"] += 1
        # NFC runs on each stretch between added tokens, so the reference is Hugging Face's own round trip
        want = ref.full.decode(ref.encode(t, True), skip_special_tokens=False).encode("utf-8")
        if r[:1] != b"S" or r[9:] != want:
            problems.add(f"decode round trip failed for {t!r}")


def check_decode(svc, ref, rng, problems, tally):
    payloads, wants = [], []
    known = sorted(ref.token_text) + sorted(ref.added)
    for _ in range(400):
        ids = [rng.choice(known) for _ in range(rng.randint(0, 40))]
        payloads.append(b"D" + struct.pack(f"<{len(ids)}I", *ids))
        wants.append(b"".join(ref.token_bytes(i) for i in ids))
    for want, r in zip(wants, svc.ask_many(payloads)):
        tally["decode"] += 1
        if r[:1] != b"S" or struct.unpack("<Q", r[1:9])[0] != len(want) or r[9:] != want:
            problems.add("decode mismatch")
    # Ids that are no token, and bodies that are not ids
    bad = [b"D" + struct.pack("<I", ref.n_ids), b"D" + struct.pack("<I", 2 ** 32 - 1), b"D" + struct.pack("<2I", 5, ref.n_ids + 7)]
    for r in svc.ask_many(bad):
        tally["decode"] += 1
        if r != b"X\x03":
            problems.add(f"unknown id gave {r!r}")
    for r in svc.ask_many([b"D\x01", b"D\x01\x02\x03", b"D\x01\x02\x03\x04\x05"]):
        tally["malformed"] += 1
        if r != b"X\x02":
            problems.add(f"bad id list gave {r!r}")


def check_invalid(svc, ref, rng, problems, tally):
    payloads, texts = [], []
    for _ in range(600):
        b = bytes(rng.randrange(256) for _ in range(rng.randint(1, 30)))
        if rng.random() < 0.5:
            b = "ok ".encode() + b + " ok".encode()
        payloads.append(b"E\x01" + b)
        texts.append(b)
    for b, r in zip(texts, svc.ask_many(payloads)):
        tally["invalid"] += 1
        try:
            t = b.decode("utf-8")
        except UnicodeDecodeError:
            if r != b"X\x01":
                problems.add(f"invalid UTF-8 {b!r} gave {r[:4]!r}")
            continue
        if r[:1] != b"I" or ids_of(r) != ref.encode(t, True):
            problems.add(f"valid random bytes {b!r} mismatch")
    for p in [b"", b"Q", b"E", b"N", b"A\x01\x02", b"F\x01", b"F" + b"\x00" * 9, b"Z" * 5]:
        tally["malformed"] += 1
        r = svc.ask(p)
        if r != b"X\x02":
            problems.add(f"malformed request {p!r} gave {r!r}")


def check_sessions(svc, ref, rng, texts, problems, tally, sessions):
    """Interleaved sessions: after every append the client's ids equal the whole text's encode."""
    pieces = vocab_pieces(ref)
    state = {}
    for key in range(1, sessions + 1):
        if rng.random() < 0.6:
            text = chat(rng, pieces)
        else:
            text = rng.choice(texts) + rng.choice(MARKERS) + rng.choice(texts)
        state[key] = {"text": "", "ids": [], "chunks": splits(rng, text)}
    keys = list(state)
    while keys:
        key = rng.choice(keys)
        st = state[key]
        chunk = st["chunks"].pop(0)
        if not st["chunks"]:
            keys.remove(key)
        payload = b"A" + struct.pack("<Q", key) + chunk.encode("utf-8")
        if rng.random() < 0.05:
            # A refused append first: bad UTF-8 must leave the session as it was
            r = svc.ask(b"A" + struct.pack("<Q", key) + b"\xff\xfe")
            tally["append"] += 1
            if r != b"X\x01":
                problems.add(f"bad append gave {r!r}")
        r = svc.ask(payload)
        tally["append"] += 1
        if r[:1] != b"A":
            problems.add(f"append gave {r[:4]!r}")
            continue
        keep, fresh = struct.unpack("<QQ", r[1:17])
        new = list(struct.unpack(f"<{fresh}I", r[17:17 + 4 * fresh]))
        total = struct.unpack("<Q", r[17 + 4 * fresh:25 + 4 * fresh])[0]
        if len(r) != 25 + 4 * fresh or keep > len(st["ids"]):
            problems.add("append reply shape")
            continue
        st["ids"] = st["ids"][:keep] + new
        st["text"] += chunk
        want = ref.encode(st["text"], True)
        if st["ids"] != want or total != len(want):
            problems.add(f"session {key} after {chunk!r}: got {st['ids'][-12:]} want {want[-12:]}")
    for key in state:
        r = svc.ask(b"F" + struct.pack("<Q", key))
        tally["free"] += 1
        if r != b"F":
            problems.add(f"free gave {r!r}")
    # A freed key starts again from nothing
    r = svc.ask(b"A" + struct.pack("<Q", 1) + b"<|im_start|>user\nhi")
    want = ref.encode("<|im_start|>user\nhi", True)
    if r[:1] != b"A" or struct.unpack("<Q", r[1:9])[0] != 0 or struct.unpack("<Q", r[9:17])[0] != len(want):
        problems.add("a freed key did not start again")
    svc.ask(b"F" + struct.pack("<Q", 1))


def check_cap(binary, tables, problems, tally):
    svc = Service(binary, tables)
    payloads = [b"A" + struct.pack("<Q", k) + b"x" for k in range(4097)]
    replies = svc.ask_many(payloads)
    tally["cap"] += 1
    if any(r[:1] != b"A" for r in replies[:4096]) or replies[4096] != b"X\x04":
        problems.add(f"session cap: last reply {replies[4096]!r}")
    # Freeing one makes room again
    if svc.ask(b"F" + struct.pack("<Q", 7)) != b"F" or svc.ask(b"A" + struct.pack("<Q", 99999) + b"y")[:1] != b"A":
        problems.add("session cap did not free a slot")
    code, rest = svc.close()
    if code != 0 or rest:
        problems.add(f"clean close gave code {code}, rest {rest!r}")
    # A length past the cap: framed B, then exit 1
    svc = Service(binary, tables)
    svc.p.stdin.write(struct.pack("<Q", 2 ** 40) + b"E\x01abc")
    svc.p.stdin.flush()
    n = struct.unpack("<Q", svc._read(8))[0]
    last = svc._read(n)
    code, rest = svc.close()
    tally["cap"] += 1
    if last != b"B" or code != 1:
        problems.add(f"over-long request gave {last!r}, code {code}")
    # A truncated last request: no reply, exit 1
    svc = Service(binary, tables)
    svc.p.stdin.write(struct.pack("<Q", 10) + b"E\x01ab")
    code, rest = svc.close()
    tally["cap"] += 1
    if code != 1 or rest:
        problems.add(f"truncated request gave code {code}, rest {rest!r}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("binary")
    c.add_argument("tables")
    c.add_argument("tokenizer")
    c.add_argument("--seed", type=int, default=0)
    c.add_argument("--texts", type=int, default=3000)
    c.add_argument("--sessions", type=int, default=80)
    t = sub.add_parser("turns")
    t.add_argument("binary")
    t.add_argument("tables")
    t.add_argument("tokenizer")
    t.add_argument("--seed", type=int, default=0)
    t.add_argument("--transcripts", type=int, default=20)
    t.add_argument("--turns", type=int, default=50)
    s = sub.add_parser("stream")
    s.add_argument("tokenizer")
    s.add_argument("out")
    s.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    ref = Reference(args.tokenizer)
    if args.cmd == "turns":
        turns(args, rng, ref)
        return
    if args.cmd == "stream":
        texts = texts_for(rng, ref, 2000)
        with open(args.out, "wb") as f:
            for k, t in enumerate(texts):
                b = t.encode("utf-8")
                for p in (b"E\x01" + b, b"N\x00" + b, b"A" + struct.pack("<Q", k % 50) + b):
                    f.write(struct.pack("<Q", len(p)) + p)
            for k in range(50):
                p = b"F" + struct.pack("<Q", k)
                f.write(struct.pack("<Q", len(p)) + p)
            p = b"D" + struct.pack("<3I", 1, 2, 3)
            f.write(struct.pack("<Q", len(p)) + p)
        print(f"wrote {len(texts)} texts as a request stream to {args.out}")
        return
    texts = texts_for(rng, ref, args.texts)
    problems = Problems()
    tally = {k: 0 for k in ("encode", "count", "roundtrip", "decode", "invalid", "malformed", "append", "free",
                            "cap")}
    svc = Service(args.binary, args.tables)
    check_texts(svc, ref, texts, problems, tally)
    check_decode(svc, ref, rng, problems, tally)
    check_invalid(svc, ref, rng, problems, tally)
    check_sessions(svc, ref, rng, texts, problems, tally, args.sessions)
    code, rest = svc.close()
    if code != 0 or rest:
        problems.add(f"close gave code {code}, rest {rest!r}")
    check_cap(args.binary, args.tables, problems, tally)
    chars = sum(len(t) for t in texts)
    print(f"seed {args.seed}: {len(texts)} texts ({chars} characters); checks {tally}; problems {problems.count}")
    for e in problems.examples:
        print("  ", e)
    sys.exit(1 if problems.count else 0)


def turn_text(rng, pieces):
    """One turn of an agent's transcript in the chat template's shape: 200 to 600 words."""
    role = rng.choice(["user", "assistant", "tool", "assistant"])
    body = " ".join(rng.choice(WORDS + pieces[:2000]) for _ in range(rng.randint(200, 600)))
    if role == "assistant" and rng.random() < 0.5:
        body = "<think>\n" + body + "\n</think>\n\n" + body[:200]
    if role == "tool":
        body = "<tool_response>\n" + body + "\n</tool_response>"
    return f"<|im_start|>{role}\n{body}<|im_end|>\n"


def turns(args, rng, ref):
    """Per-turn cost over a growing transcript: Hugging Face re-encodes the whole transcript every turn (how an agent
    counts its prompt), the service appends the new turn to a session (one request through its pipe). The ids after
    the last turn are compared."""
    import statistics
    import time
    pieces = vocab_pieces(ref)
    svc = Service(args.binary, args.tables)
    hf = [[] for _ in range(args.turns)]
    ours = [[] for _ in range(args.turns)]
    mismatches = 0
    tokens_at_end = []
    for key in range(1, args.transcripts + 1):
        text, ids = "", []
        for t in range(args.turns):
            chunk = turn_text(rng, pieces)
            text += chunk
            t0 = time.perf_counter()
            want = ref.full.encode(text, add_special_tokens=False).ids
            hf[t].append(time.perf_counter() - t0)
            payload = b"A" + struct.pack("<Q", key) + chunk.encode("utf-8")
            t0 = time.perf_counter()
            r = svc.ask(payload)
            ours[t].append(time.perf_counter() - t0)
            keep, fresh = struct.unpack("<QQ", r[1:17])
            ids = ids[:keep] + list(struct.unpack(f"<{fresh}I", r[17:17 + 4 * fresh]))
        if ids != want:
            mismatches += 1
        tokens_at_end.append(len(want))
        svc.ask(b"F" + struct.pack("<Q", key))
    svc.close()
    print(f"{args.transcripts} transcripts of {args.turns} turns, {statistics.median(tokens_at_end):.0f} tokens at the "
          f"end (median); id mismatches after the last turn: {mismatches}")
    for t in (0, 9, 24, args.turns - 1):
        h, o = statistics.median(hf[t]), statistics.median(ours[t])
        print(f"turn {t + 1}: Hugging Face re-encode {h * 1e6:.0f} us, service append {o * 1e6:.0f} us; "
              f"the append is {100 * o / h:.1f}% of the re-encode")
    th = statistics.median([sum(hf[t][k] for t in range(args.turns)) for k in range(args.transcripts)])
    to = statistics.median([sum(ours[t][k] for t in range(args.turns)) for k in range(args.transcripts)])
    print(f"all {args.turns} turns of one transcript: Hugging Face {th * 1e3:.1f} ms, service {to * 1e3:.1f} ms "
          f"({th / to:.1f} times)")


if __name__ == "__main__":
    main()
