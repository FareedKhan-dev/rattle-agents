"""Race of the grammar masks against XGrammar and llguidance (predictions/predictions_d3.md, P7).

    python3 race_masks.py BINARY TABLES TOKENIZER_DIR [--seed 3] [--schemas 20] [--outputs 5] [--out FILE]

Every engine gets the same grammar: Qwen3.5's tool-call format for a set of tools, where a call names one tool, each
parameter comes at most once and in any order, every required one must come, and a string value may not hold the four
words that end one. The engines are:
    ours        the mask service: each request carries the tools and the text so far, and nothing is kept between them
    xgrammar    the grammar as EBNF, compiled once per tool set over the vocabulary, then one matcher per answer
    llguidance  the grammar in its Lark form, one matcher per answer
Generated answers are cut into the tokenizer's own tokens. At every position each engine gives its mask over the
248,320 logits; the answer's next token must be allowed by all of them, and the engine then takes that token.
Measured: the time to prepare a tool set, the time a mask takes (ours with its round trip through a pipe), and the
tokens on which the masks differ. Ours is also compared with the reference mask at a sample of positions.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import struct
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mask_ref as R  # noqa: E402
from mask_bench import Reference, WIDTH, bits, m_request, read_tables  # noqa: E402

CLOSE = b"\n</parameter>\n"
WORDS_ENDING = ["</function>", "</parameter>", "</tool_call>", "<parameter="]


# ---- the grammar, written for each engine ----

def string_states() -> tuple[list[dict], int]:
    """The string value's automaton (`mask_ref.string`), as states with transitions on ASCII bytes and on any other
    character. A transition gives the next state, "end" (only the closing newline is left) or nothing (refused)."""
    g = R.compile_schema(b"Ff\nKs1k\n")
    first = R.walk(g, R.start(), b"<tool_call>\n<function=f>\n<parameter=k>\n")
    assert first[0] == R.M_STR
    index, todo, states = {first: 0}, [first], []
    while todo:
        s = todo.pop(0)
        moves = {}
        for c in list(range(128)) + [0x80]:
            t = R.step(g, s, c)
            if t[0] == R.M_DEAD:
                moves[c] = None
            elif t[0] == R.M_LIT:
                moves[c] = "end"
            else:
                if t not in index:
                    index[t] = len(index)
                    todo.append(t)
                moves[c] = index[t]
        states.append(moves)
    # Merge states that no text can tell apart
    group = [0] * len(states)
    while True:
        keys = [tuple(-1 if v is None else -2 if v == "end" else group[v] for v in m.values()) for m in states]
        order: dict = {}
        new = [order.setdefault((group[i], k), len(order)) for i, k in enumerate(keys)]
        if len(order) == len(set(group)):
            break
        group = new
    merged = {}
    for i, m in enumerate(states):
        merged.setdefault(group[i], {c: (v if v in (None, "end") else group[v]) for c, v in m.items()})
    return merged, group[0]


def char_class(codes: list[int], negated: bool) -> str:
    out = ""
    for c in codes:
        ch = chr(c)
        out += {"\n": "\\n", "\r": "\\r", "\t": "\\t"}.get(ch) or (
            "\\x%02x" % c if c < 32 or c == 127 else "\\" + ch if ch in "\\]^-[" else ch)
    return "[" + ("^" if negated else "") + out + "]"


def quoted(b: bytes) -> str:
    return '"' + b.decode().replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def tool_rules(fns: list[dict], names: dict) -> list[str]:
    """`call` and one rule per tool and set of parameters already given, in the syntax both engines share."""
    sep, value = names["sep"], names["value"]
    rules = ["call" + sep + quoted(b"<tool_call>\n<function=") + " (" + " | ".join(
        quoted(f["name"] + b">\n") + f" f{i}_0" for i, f in enumerate(fns)) + ")"]
    for i, f in enumerate(fns):
        required = sum(1 << k for k, p in enumerate(f["params"]) if p["required"])
        for used in range(1 << len(f["params"])):
            options = [quoted(b"<parameter=" + p["key"] + b">\n") + " " + value(p) + f" f{i}_{used | 1 << k}"
                       for k, p in enumerate(f["params"]) if not used >> k & 1]
            if required & ~used == 0:
                options.append(quoted(b"</function>\n</tool_call>"))
            rules.append(f"f{i}_{used}" + sep + " | ".join(options))
    return rules


def ebnf(fns: list[dict]) -> str:
    states, first = string_states()

    def value(p):
        if p["type"] == "s":
            return f"str{first}"
        body = {"i": '"-"? [0-9]+', "b": '("true" | "false")',
                "e": "(" + " | ".join(quoted(e) for e in p["enum"]) + ")"}[p["type"]]
        return body + " " + quoted(CLOSE)

    rules = ['root ::= call ("\\n" call)*'] + tool_rules(fns, {"sep": " ::= ", "value": value})
    for i, moves in states.items():
        other = moves[0x80]
        options = []
        targets = {}
        for c in range(128):
            targets.setdefault(moves[c], []).append(c)
        for t, codes in targets.items():
            if t is None or t == other:
                continue
            options.append(char_class(codes, False) + (' "\\n"' if t == "end" else f" str{t}"))
        if other is not None:
            special = [c for c in range(128) if moves[c] != other]
            options.append(char_class(special, True) + f" str{other}")
        rules.append(f"str{i} ::= " + " | ".join(options))
    return "\n".join(rules) + "\n"


def lark(fns: list[dict]) -> str:
    close = r"\n<\/parameter>\n"

    def value(p):
        if p["type"] == "e":
            return "ENUM_" + "_".join(e.decode().upper() for e in p["enum"])   # a terminal's name is in capitals
        return {"s": "STRVAL", "i": "INTVAL", "b": "BOOLVAL"}[p["type"]]

    rules = ["%llguidance {}", 'start: call ("\\n" call)*'] + tool_rules(fns, {"sep": ": ", "value": value})
    enums = {tuple(p["enum"]) for f in fns for p in f["params"] if p["type"] == "e"}
    for e in sorted(enums):
        rules.append("ENUM_" + "_".join(x.decode().upper() for x in e) + ": /(" + "|".join(x.decode() for x in e) + ")"
                     + close + "/")
    held = "|".join(w.replace("/", r"\/") for w in WORDS_ENDING)
    rules += [f"INTVAL: /-?[0-9]+{close}/", f"BOOLVAL: /(true|false){close}/",
              'STRVAL: BODY ' + quoted(CLOSE), f"BODY: /(?s:.*)/ & ~/(?s:.*)({held})(?s:.*)/"]
    # llguidance keeps a tokenizer's added tokens apart from text, so the two marks that are one token each are named
    # as tokens as well; the other two engines take either spelling from the text alone
    q = quoted
    text = "\n".join(rules) + "\n"
    text = text.replace(q(b"<tool_call>\n<function="), '(<tool_call> | "<tool_call>") ' + q(b"\n<function="))
    return text.replace(q(b"</function>\n</tool_call>"), q(b"</function>\n") + ' (</tool_call> | "</tool_call>")')


# ---- the engines ----

class Ours:
    def __init__(self, binary: str, tables: str):
        self.p = subprocess.Popen(["bash", "-c", 'exec "$0" 3< "$1"', binary, tables], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, bufsize=0)

    def read(self, n: int) -> bytes:
        out = bytearray()
        while len(out) < n:
            chunk = self.p.stdout.read(n - len(out))
            if not chunk:
                raise RuntimeError("the service closed its output")
            out += chunk
        return bytes(out)

    def ask(self, payload: bytes) -> bytes:
        self.p.stdin.write(struct.pack("<Q", len(payload)) + payload)
        return self.read(struct.unpack("<Q", self.read(8))[0])


def pct(xs: list[float], q: float) -> float:
    s = sorted(xs)
    return s[int(q * (len(s) - 1))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("binary")
    ap.add_argument("tables")
    ap.add_argument("tokenizer")
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--schemas", type=int, default=20)
    ap.add_argument("--outputs", type=int, default=5)
    ap.add_argument("--check", type=int, default=60, help="positions compared with the reference mask")
    ap.add_argument("--skip", default="", help="engines to leave out, comma separated")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    from transformers import AutoTokenizer
    tok = AutoTokenizer.from_pretrained(a.tokenizer)
    vocab, added = read_tables(a.tables)
    ref = Reference(vocab, added, WIDTH)
    stops = [added[b"<|im_end|>"], added[b"<|endoftext|>"]]
    r = random.Random(a.seed)
    sets = []
    for _ in range(a.schemas):
        fns, schema = R.make_schema(r)
        sets.append((fns, schema, [R.generate(r, fns) for _ in range(a.outputs)]))
    service = Ours(a.binary, a.tables)
    engines: dict = {"ours": {"mask_us": [], "prepare_ms": [], "refused": 0, "positions": 0}}
    masks: dict[tuple, dict[str, np.ndarray]] = {}
    versions = {}

    # ours: one request per position, the text so far in each
    for s, (fns, schema, outputs) in enumerate(sets):
        for o, text in enumerate(outputs):
            ids = tok.encode(text.decode("utf-8", "strict"), add_special_tokens=False)
            so_far = b""
            for k, i in enumerate(ids + [stops[0]]):
                t0 = time.perf_counter()
                reply = service.ask(m_request(WIDTH, schema, so_far))
                engines["ours"]["mask_us"].append((time.perf_counter() - t0) * 1e6)
                mask = np.frombuffer(reply[1:], dtype=np.uint8)
                masks[(s, o, k)] = {"ours": mask}
                engines["ours"]["positions"] += 1
                engines["ours"]["refused"] += not mask[i // 8] >> (i % 8) & 1
                if k < len(ids):
                    so_far = text[:len(tok.decode(ids[:k + 1]).encode("utf-8"))]
    t = []
    for _ in range(300):                                   # the pipe and the framing alone: a refused tiny request
        t0 = time.perf_counter()
        service.ask(b"Q")
        t.append((time.perf_counter() - t0) * 1e6)
    engines["ours"]["round_trip_us"] = round(statistics.median(t), 1)

    skip = set(a.skip.split(","))
    if "xgrammar" not in skip:
        import xgrammar as xgr
        versions["xgrammar"] = getattr(xgr, "__version__", "")
        info = xgr.TokenizerInfo.from_huggingface(tok, vocab_size=WIDTH, stop_token_ids=stops)
        compiler = xgr.GrammarCompiler(info, max_threads=8, cache_enabled=False)
        e = engines["xgrammar"] = {"mask_us": [], "prepare_ms": [], "refused": 0, "positions": 0}
        buf = xgr.allocate_token_bitmask(1, info.vocab_size)
        for s, (fns, schema, outputs) in enumerate(sets):
            t0 = time.perf_counter()
            compiled = compiler.compile_grammar(xgr.Grammar.from_ebnf(ebnf(fns)))
            e["prepare_ms"].append((time.perf_counter() - t0) * 1e3)
            for o, text in enumerate(outputs):
                m = xgr.GrammarMatcher(compiled)
                ids = tok.encode(text.decode(), add_special_tokens=False)
                for k, i in enumerate(ids + [stops[0]]):
                    t0 = time.perf_counter()
                    m.fill_next_token_bitmask(buf)
                    e["mask_us"].append((time.perf_counter() - t0) * 1e6)
                    mask = buf.numpy().view(np.uint8).reshape(-1)[: (WIDTH + 7) // 8].copy()
                    masks[(s, o, k)]["xgrammar"] = mask
                    e["positions"] += 1
                    ok = bool(mask[i // 8] >> (i % 8) & 1)
                    e["refused"] += not ok
                    if not ok or not m.accept_token(i):
                        break
    if "llguidance" not in skip:
        import llguidance
        import llguidance.hf
        import llguidance.numpy as lln
        versions["llguidance"] = getattr(llguidance, "__version__", "")
        lltok = llguidance.hf.from_tokenizer(tok, n_vocab=WIDTH)
        e = engines["llguidance"] = {"mask_us": [], "prepare_ms": [], "refused": 0, "positions": 0}
        buf = lln.allocate_token_bitmask(1, WIDTH)
        for s, (fns, schema, outputs) in enumerate(sets):
            t0 = time.perf_counter()
            base = llguidance.LLMatcher(lltok, lark(fns))
            if base.is_error():
                raise RuntimeError("llguidance: " + str(base.get_error())[:500])
            e["prepare_ms"].append((time.perf_counter() - t0) * 1e3)
            for o, text in enumerate(outputs):
                m = base.deep_copy()
                ids = tok.encode(text.decode(), add_special_tokens=False)
                for k, i in enumerate(ids + [stops[0]]):
                    t0 = time.perf_counter()
                    lln.fill_next_token_bitmask(m, buf, 0)
                    e["mask_us"].append((time.perf_counter() - t0) * 1e6)
                    mask = buf.view(np.uint8).reshape(-1)[: (WIDTH + 7) // 8].copy()
                    masks[(s, o, k)]["llguidance"] = mask
                    e["positions"] += 1
                    ok = bool(mask[i // 8] >> (i % 8) & 1)
                    e["refused"] += not ok
                    if not ok or (k < len(ids) and not m.consume_token(i)):
                        break

    # Where the masks differ from ours, and by which tokens
    result: dict = {"seed": a.seed, "tool_sets": a.schemas, "answers": a.schemas * a.outputs, "logits": WIDTH,
                    "versions": versions, "engines": {}}
    popcount = np.array([bin(i).count("1") for i in range(256)], dtype=np.int64)
    for name, e in engines.items():
        row = {"positions": e["positions"], "answer_tokens_refused": e["refused"],
               "mask_us_median": round(statistics.median(e["mask_us"]), 1), "mask_us_p99": round(pct(e["mask_us"], 0.99), 1)}
        if e["prepare_ms"]:
            row["prepare_ms_median"] = round(statistics.median(e["prepare_ms"]), 2)
            row["prepare_ms_max"] = round(max(e["prepare_ms"]), 2)
        if "round_trip_us" in e:
            row["round_trip_us"] = e["round_trip_us"]
        if name != "ours":
            same = differ = only_ours = only_theirs = 0
            examples: dict = {}
            for key, m in masks.items():
                if name not in m:
                    continue
                x = m["ours"] ^ m[name]
                if not x.any():
                    same += 1
                    continue
                differ += 1
                mine, theirs = m["ours"] & x, m[name] & x
                only_ours += int(popcount[mine].sum())
                only_theirs += int(popcount[theirs].sum())
                if len(examples) < 12:
                    for side, bitset in (("ours", mine), ("theirs", theirs)):
                        for i in sorted(bits(bytes(bitset)))[:2]:
                            piece = vocab[i] if i < len(vocab) else b"added token"
                            examples.setdefault(f"{side} only", {})[str(i)] = repr(piece)
            row |= {"positions_with_the_same_mask": same, "positions_that_differ": differ,
                    "tokens_only_ours_allows": only_ours, "tokens_only_theirs_allows": only_theirs,
                    "examples": examples}
        result["engines"][name] = row

    # Ours against the reference mask, at a sample of positions
    wrong = checked = 0
    compiled_sets = {}
    for key in r.sample(sorted(masks), min(a.check, len(masks))):
        s, o, k = key
        fns, schema, outputs = sets[s]
        g = compiled_sets.setdefault(s, R.compile_schema(schema))
        ids = tok.encode(outputs[o].decode(), add_special_tokens=False)
        so_far = outputs[o][:len(tok.decode(ids[:k]).encode("utf-8"))]
        want = ref.fast(g, R.walk(g, R.start(), so_far))
        checked += 1
        wrong += bits(bytes(masks[key]["ours"])) != want
    result["ours_against_reference"] = {"positions": checked, "different": wrong}
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
