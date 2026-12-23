"""Builds the table file the BPE crate reads from descriptor 3 (`tok.bin`), from a Hugging Face tokenizer.json.

    python3 -I build_tables.py TOKENIZER_DIR OUT.bin

Everything the Rattle tokenizer needs to give Hugging Face's ids comes from Hugging Face itself:
- the vocabulary (each token's raw bytes, from the ByteLevel alphabet), the merges in rank order (as token ids),
  each byte's own token, and the added tokens;
- the split regex's classes for every code point (letter or mark, number, whitespace, CR, LF, other), found by
  running the tokenizer's own `Split` pre-tokenizer on small probes around the code point, so the classes are the
  regex engine's own (its Unicode version, its `\\s`). Letters and marks behave the same in this regex, so they share
  one class. The case-insensitive contractions (`'s`, `'re`, ...) are probed the same way for every code point;
- NFC: the full canonical decompositions, the combining classes and the primary compositions come from Python's
  `unicodedata`, and every one is checked against the tokenizer's own NFC normalizer; a code point whose NFC differs
  is reported and the normalizer's answer wins for single code points, and a mark the normalizer does not reorder
  (an older Unicode) is a starter. Each code point that NFC can change, or that
  can join a neighbour, carries a flag, so a text without one skips normalization.

The file (all numbers u32, little-endian): b"QTK1"; n_vocab; byte_id[256]; n_merges, (left, right, result) per
merge in rank order; n_added, (id, length, bytes) each; for every id below n_vocab, (length, bytes); 0x110000 class
bytes (low 3 bits: 0 other, 1 letter or mark, 2 number, 3 whitespace, 4 CR, 5 LF; 8: NFC may change it); n_folds,
(code point, ASCII letter) each for the contractions; n_decomp, (code point, n, n code points) each; n_ccc,
(code point, class) each; n_comp, (first, second, composite) each.
"""
from __future__ import annotations

import json
import struct
import sys
import unicodedata
from pathlib import Path

from tokenizers import Regex, Tokenizer, normalizers, pre_tokenizers


def bytes_to_unicode() -> dict[int, str]:
    """GPT-2's map from each byte to the character standing for it in the ByteLevel alphabet."""
    keep = list(range(ord("!"), ord("~") + 1)) + list(range(0xA1, 0xAC + 1)) + list(range(0xAE, 0xFF + 1))
    chars = list(keep)
    n = 0
    for b in range(256):
        if b not in keep:
            keep.append(b)
            chars.append(256 + n)
            n += 1
    return {b: chr(c) for b, c in zip(keep, chars)}


def u32(*values: int) -> bytes:
    return struct.pack("<%dI" % len(values), *values)


def main() -> None:
    src, out_path = Path(sys.argv[1]), Path(sys.argv[2])
    spec = json.loads((src / "tokenizer.json").read_text(encoding="utf-8"))
    tok = Tokenizer.from_file(str(src / "tokenizer.json"))
    model = spec["model"]
    vocab: dict[str, int] = model["vocab"]
    n_vocab = max(vocab.values()) + 1
    assert sorted(vocab.values()) == list(range(n_vocab)), "vocabulary ids are not 0..n-1"
    byte_char = bytes_to_unicode()
    char_byte = {c: b for b, c in byte_char.items()}

    def raw(token: str) -> bytes:
        return bytes(char_byte[c] for c in token)

    byte_id = [vocab[byte_char[b]] for b in range(256)]
    merges = []
    for m in model["merges"]:
        a, b = m.split(" ") if isinstance(m, str) else m
        merges.append((vocab[a], vocab[b], vocab[a + b]))
    added = [(a["id"], a["content"].encode("utf-8")) for a in spec["added_tokens"]]
    tokens = [b""] * n_vocab
    for t, i in vocab.items():
        tokens[i] = raw(t)

    # ---- the split regex's classes, probed on the tokenizer's own Split ----
    pattern = spec["pre_tokenizer"]["pretokenizers"][0]["pattern"]["Regex"]
    split = pre_tokenizers.Split(Regex(pattern), behavior="isolated")

    def pieces(s: str) -> int:
        return len(split.pre_tokenize_str(s))

    classes = bytearray(0x110000)
    counts = [0] * 6
    for cp in range(0x110000):
        if 0xD800 <= cp < 0xE000:
            continue
        c = chr(cp)
        if cp == 0x0D:
            k = 4
        elif cp == 0x0A:
            k = 5
        elif pieces(c + c) == 2:
            k = 2
        elif pieces("a" + c + "a") == 1:
            k = 1
        elif cp == 0x20 or pieces(c + "!") == 2:
            k = 3
        else:
            k = 0
        classes[cp] = k
        counts[k] += 1
    print("classes (other, letter or mark, number, space, CR, LF):", counts)

    # The contractions match case-insensitively: which code points stand for each letter of them
    folds = []
    for cp in range(0x80, 0x110000):
        if classes[cp] != 1:
            continue
        c = chr(cp)
        # (probe, the ASCII letter the code point stands for, the length of the contraction piece)
        for probe, letter, length in (("'%sx", "s", 2), ("'%sex", "r", 3), ("'r%sx", "e", 3), ("'%slx", "l", 3),
                                      ("'l%sx", "l", 3)):
            got = split.pre_tokenize_str(probe % c)
            if len(got) == 2 and got[0][1] == (0, length):
                folds.append((cp, ord(letter)))
    folds = sorted(set(folds))
    print("extra contraction letters:", [(hex(cp), chr(l)) for cp, l in folds])

    # ---- NFC ----
    nfc = normalizers.NFC()
    decomp, ccc, comp = [], [], []
    differs = []

    def full(cp: int) -> list[int]:
        d = unicodedata.decomposition(chr(cp))
        if not d or d.startswith("<"):
            return [cp]
        out = []
        for part in d.split():
            out += full(int(part, 16))
        return out

    seconds = set()
    for cp in range(0x110000):
        if 0xD800 <= cp < 0xE000:
            continue
        c = chr(cp)
        f = full(cp)
        if f != [cp]:
            decomp.append((cp, f))
        k = unicodedata.combining(c)
        if k:
            ccc.append((cp, k))
        d = unicodedata.decomposition(c)
        if d and not d.startswith("<") and len(d.split()) == 2:
            a, b = (int(x, 16) for x in d.split())
            if unicodedata.normalize("NFC", chr(a) + chr(b)) == c:
                comp.append((a, b, cp))
                seconds.add(b)
        if nfc.normalize_str(c) != unicodedata.normalize("NFC", c):
            differs.append(cp)
    for a, b, cp in comp:
        if nfc.normalize_str(chr(a) + chr(b)) != chr(cp):
            differs.append(cp)
    print("decompositions", len(decomp), "combining classes", len(ccc), "compositions", len(comp),
          "code points where the tokenizer's NFC differs from Python's:", [hex(x) for x in differs[:20]],
          len(differs))
    # Where the tokenizer's NFC keeps a code point that Python's data would compose or decompose (a table the
    # tokenizer's normalizer lacks), its answer wins: that code point gets no decomposition and no composition
    for cp in differs:
        if nfc.normalize_str(chr(cp)) == chr(cp):
            decomp = [(x, f) for x, f in decomp if x != cp]
            comp = [(a, b, x) for a, b, x in comp if x != cp]
    for a, b, cp in comp:
        assert nfc.normalize_str(chr(a) + chr(b)) == chr(cp), hex(cp)
    print("after the tokenizer's answers: decompositions", len(decomp), "compositions", len(comp))
    # A combining class never changes once its code point is assigned, but the tokenizer's NFC knows an older
    # Unicode: a mark it does not know is a starter there (class 0), and canonical ordering never moves it. So each
    # mark is probed: one of class 2 or more must move after U+0334 (class 1); one of class 1 must move before U+0301
    # (class 230) placed in front of it. A mark that NFC changes on its own keeps its class (its parts are sorted).
    known = []
    for cp, k in ccc:
        c = chr(cp)
        if nfc.normalize_str(c) != c:
            known.append((cp, k))
        elif k >= 2 and nfc.normalize_str(c + "\u0334") == "\u0334" + c:
            known.append((cp, k))
        elif k == 1 and nfc.normalize_str("\u0301" + c) == c + "\u0301":
            known.append((cp, k))
    unknown = sorted(set(cp for cp, _ in ccc) - set(cp for cp, _ in known))
    print("combining classes the tokenizer's NFC knows:", len(known), "of", len(ccc), "; starters there:",
          len(unknown), [hex(x) for x in unknown[:12]])
    ccc = known
    # Hangul syllables compose by rule; their vowels and trailing consonants join a preceding syllable
    for cp in list(range(0x1161, 0x1176)) + list(range(0x11A8, 0x11C3)):
        seconds.add(cp)
    flagged = 0
    for cp in range(0x110000):
        if 0xD800 <= cp < 0xE000:
            continue
        c = chr(cp)
        if (unicodedata.normalize("NFC", c) != c or unicodedata.combining(c) or cp in seconds
                or nfc.normalize_str(c) != c):
            classes[cp] |= 8
            flagged += 1
    print("code points flagged for NFC:", flagged)

    out = bytearray(b"QTK1")
    out += u32(n_vocab)
    out += u32(*byte_id)
    out += u32(len(merges))
    for m in merges:
        out += u32(*m)
    out += u32(len(added))
    for i, s in added:
        out += u32(i, len(s)) + s
    for t in tokens:
        out += u32(len(t)) + t
    out += classes
    out += u32(len(folds))
    for cp, letter in folds:
        out += u32(cp, letter)
    out += u32(len(decomp))
    for cp, f in decomp:
        out += u32(cp, len(f), *f)
    out += u32(len(ccc))
    for cp, k in ccc:
        out += u32(cp, k)
    out += u32(len(comp))
    for a, b, cp in comp:
        out += u32(a, b, cp)
    out_path.write_bytes(bytes(out))
    print(f"wrote {out_path}: {len(out)} bytes; vocab {n_vocab}, merges {len(merges)}, added {len(added)}")


if __name__ == "__main__":
    main()
