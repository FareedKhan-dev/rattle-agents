"""Reference for the grammar masks (services/grammar_masks/src/main.rt), written in plain Python.

It holds three things:
- a line-for-line model of the service's automaton (`compile`, `step`) and its fast mask (`mask_fast`: string values
  walk only the tokens that hold `>` or `=`, other states only the tokens whose first byte fits);
- an independent acceptor of whole outputs (`accepts`, regular expressions written from the format, not from the
  automaton) and a generator of valid outputs (`generate`);
- `check`: on a seeded schema and a vocabulary of real-looking pieces, (1) every generated output walks to DONE and
  the regular expressions accept it, (2) mutated outputs get the same verdict from both, (3) every live state has a
  completion (a bounded search), (4) the fast mask equals the mask by walking every token, and (5) every token of a
  generated output is allowed at its place.

Run: python -I bench/grammar_masks/mask_ref.py check [--seed N]
"""

import random
import re
import sys

M_LIT, M_NAME, M_PSTART, M_KEY, M_STR, M_INT, M_WORD, M_DONE, M_DEAD = range(9)
W_HEAD, W_NAME_NL, W_KEY_NL, W_POPEN, W_FCLOSE, W_CLOSER, W_FALSE = 0, 1, 2, 3, 4, 5, 6
W_PATTERNS, W_PARAM_END = 8, 9
FIXED = [b"\n<tool_call>\n<function=", b"\n", b"\n", b"<parameter=", b"</function>\n</tool_call>",
         b"\n</parameter>\n", b"false", b"true", b"</function>", b"</parameter>", b"</tool_call>", b"<parameter="]
PATTERNS = [b"</function>", b"</parameter>", b"</tool_call>", b"<parameter="]
T_STRING, T_INTEGER, T_BOOLEAN, T_ENUM = range(4)
TYPES = {ord("s"): T_STRING, ord("i"): T_INTEGER, ord("b"): T_BOOLEAN, ord("e"): T_ENUM}


class Grammar:
    def __init__(self):
        self.words = list(FIXED)
        self.kind = [T_STRING] * len(FIXED)
        self.enum = [(0, 0)] * len(FIXED)
        self.names = (0, 0)
        self.keys = []      # per function: (lo, hi)
        self.required = []  # per function: bit mask


def compile_schema(s):
    """The service's three passes; None when a rule is broken."""
    g = Grammar()
    if s and not s.endswith(b"\n"):
        return None
    lines = s.split(b"\n")[:-1] if s else []
    lo = len(g.words)
    for line in lines:
        if not line or line[0] not in b"FKE":
            return None
        if line[0] == ord("F"):
            name = line[1:]
            if not name or b">" in name:
                return None
            if len(g.words) > lo and not g.words[-1] < name:
                return None
            g.words.append(name); g.kind.append(T_STRING); g.enum.append((0, 0))
            g.keys.append((0, 0)); g.required.append(0)
    g.names = (lo, len(g.words))
    if g.names[0] == g.names[1]:
        return None
    keys_lo = len(g.words)
    f = 0
    for line in lines:
        if line[0] == ord("F"):
            f += 1
            g.keys[f - 1] = (len(g.words), len(g.words))
        elif line[0] == ord("K"):
            if f == 0 or len(line) < 4 or line[1] not in TYPES or line[2] not in b"01":
                return None
            name = line[3:]
            if not name or b">" in name:
                return None
            klo, _ = g.keys[f - 1]
            if len(g.words) > klo and not g.words[-1] < name:
                return None
            w = len(g.words)
            if w - klo >= 64:
                return None
            g.words.append(name); g.kind.append(TYPES[line[1]]); g.enum.append((0, 0))
            g.keys[f - 1] = (klo, w + 1)
            if line[2] == ord("1"):
                g.required[f - 1] |= 1 << (w - klo)
    keys_hi = len(g.words)
    key, seen = keys_lo, 0
    for line in lines:
        if line[0] == ord("K"):
            key = keys_lo + seen
            seen += 1
            g.enum[key] = (len(g.words), len(g.words))
        elif line[0] == ord("E"):
            if seen == 0 or g.kind[key] != T_ENUM or len(line) < 2:
                return None
            word = line[1:]
            elo, _ = g.enum[key]
            if len(g.words) > elo and not g.words[-1] < word:
                return None
            g.words.append(word); g.kind.append(T_STRING); g.enum.append((0, 0))
            g.enum[key] = (elo, len(g.words))
    for k in range(keys_lo, keys_hi):
        if g.kind[k] == T_ENUM and g.enum[k][1] <= g.enum[k][0]:
            return None
    return g


# A state: (mode, word, pos, lo, hi, func, used, key, nl, nl_lt), as the service's [u64; 10]
def start():
    return (M_LIT, W_HEAD, 1, 0, 0, 0, 0, 0, 0, 0)


def rep(s, **kw):
    names = ["mode", "word", "pos", "lo", "hi", "func", "used", "key", "nl", "nl_lt"]
    t = list(s)
    for k, v in kw.items():
        t[names.index(k)] = v
    return tuple(t)


def dead(s):
    return rep(s, mode=M_DEAD)


def to_word(s, w, pos):
    return rep(s, mode=M_LIT, word=w, pos=pos)


def wbyte(g, w, i):
    return g.words[w][i] if w < len(g.words) and i < len(g.words[w]) else 256


def narrow(g, lo, hi, pos, c):
    a = lo
    while a < hi and wbyte(g, a, pos) != c:
        a += 1
    b = a
    while b < hi and wbyte(g, b, pos) == c:
        b += 1
    return a, b


def unused(g, s, k):
    klo = g.keys[s[5]][0]
    return k >= klo and k - klo < 64 and not (s[6] >> (k - klo)) & 1


def any_unused(g, s, lo, hi):
    return any(unused(g, s, k) for k in range(lo, hi))


def after_word(g, s, w):
    s = rep(s, pos=0)
    if w == W_HEAD:
        return rep(s, mode=M_NAME, lo=g.names[0], hi=g.names[1])
    if w in (W_NAME_NL, W_CLOSER):
        return rep(s, mode=M_PSTART)
    if w == W_POPEN:
        lo, hi = g.keys[s[5]]
        return rep(s, mode=M_KEY, lo=lo, hi=hi)
    if w == W_KEY_NL:
        kind = g.kind[s[7]]
        if kind == T_INTEGER:
            return rep(s, mode=M_INT)
        if kind == T_BOOLEAN:
            return rep(s, mode=M_WORD, lo=W_FALSE, hi=W_FALSE + 2)
        if kind == T_ENUM:
            lo, hi = g.enum[s[7]]
            return rep(s, mode=M_WORD, lo=lo, hi=hi)
        return rep(s, mode=M_STR, nl=0, nl_lt=0)
    if w == W_FCLOSE:
        return rep(s, mode=M_DONE)
    return dead(s)


def choose(g, s, c):
    mode, lo, hi, pos = s[0], s[3], s[4], s[2]
    end = 10 if mode == M_WORD else ord(">")
    if c == end and pos > 0 and lo < hi and len(g.words[lo]) == pos:
        if mode == M_NAME:
            return to_word(rep(s, func=lo - g.names[0], used=0), W_NAME_NL, 0)
        if mode == M_KEY:
            if not unused(g, s, lo):
                return dead(s)
            bit = lo - g.keys[s[5]][0]
            return to_word(rep(s, used=s[6] | (1 << bit), key=lo), W_KEY_NL, 0)
        return to_word(s, W_CLOSER, 1)
    a, b = narrow(g, lo, hi, pos, c)
    if a >= b or (mode == M_KEY and not any_unused(g, s, a, b)):
        return dead(s)
    return rep(s, lo=a, hi=b, pos=pos + 1)


def pstart(g, s, c):
    if s[2] == 0:
        return rep(s, pos=1) if c == ord("<") else dead(s)
    f = s[5]
    if c == ord("p") and any_unused(g, s, *g.keys[f]):
        return to_word(s, W_POPEN, 2)
    if c == ord("/") and g.required[f] & ~s[6] == 0:
        return to_word(s, W_FCLOSE, 2)
    return dead(s)


def integer(s, c):
    if 48 <= c <= 57:
        return rep(s, pos=2)
    if c == ord("-") and s[2] == 0:
        return rep(s, pos=1)
    if c == 10 and s[2] == 2:
        return to_word(s, W_CLOSER, 1)
    return dead(s)


def string(g, s, c):
    pos = s[2]
    if pos > 0:
        a, b = narrow(g, s[3], s[4], pos, c)
        if a < b:
            if len(g.words[a]) == pos + 1:
                return to_word(s, W_CLOSER, 13) if a == W_PARAM_END and s[9] == 1 else dead(s)
            return rep(s, lo=a, hi=b, pos=pos + 1, nl=0)
    if c == ord("<"):
        s = rep(s, nl_lt=s[8], pos=1, lo=W_PATTERNS, hi=W_PATTERNS + 4)
    else:
        s = rep(s, pos=0)
    return rep(s, nl=1 if c == 10 else 0)


def step(g, s, c):
    mode = s[0]
    if mode == M_LIT:
        w, pos = s[1], s[2]
        if wbyte(g, w, pos) != c:
            return dead(s)
        return to_word(s, w, pos + 1) if pos + 1 < len(g.words[w]) else after_word(g, s, w)
    if mode in (M_NAME, M_KEY, M_WORD):
        return choose(g, s, c)
    if mode == M_PSTART:
        return pstart(g, s, c)
    if mode == M_STR:
        return string(g, s, c)
    if mode == M_INT:
        return integer(s, c)
    if mode == M_DONE and c == 10:
        return to_word(s, W_HEAD, 1)
    return dead(s)


def walk(g, s, data):
    for c in data:
        s = step(g, s, c)
        if s[0] == M_DEAD:
            return s
    return s


# ---- the vocabulary and the two masks ----

ADDED = {"open": b"<tool_call>", "close": b"</tool_call>", "stop_a": b"<|im_end|>", "stop_b": b"<|endoftext|>"}


def mask_slow(g, vocab, added, s):
    """Every token walked: the definition."""
    allowed = set()
    for i, tok in enumerate(vocab):
        if tok and walk(g, s, tok)[0] != M_DEAD:
            allowed.add(i)
    if s[0] != M_STR:
        for name in ("open", "close"):
            if walk(g, s, ADDED[name])[0] != M_DEAD:
                allowed.add(added[name])
    if s[0] == M_DONE:
        allowed.add(added["stop_a"]); allowed.add(added["stop_b"])
    return allowed


def mask_fast(g, vocab, added, s):
    """The service's way: buckets by first byte, and the `>`/`=` list in string values."""
    allowed = set()
    if s[0] == M_STR:
        allowed = {i for i, tok in enumerate(vocab) if tok}
        for i, tok in enumerate(vocab):
            if tok and (b">" in tok or b"=" in tok) and walk(g, s, tok)[0] == M_DEAD:
                allowed.discard(i)
    else:
        buckets = {}
        for i, tok in enumerate(vocab):
            if tok:
                buckets.setdefault(tok[0], []).append(i)
        for c in range(256):
            if step(g, s, c)[0] == M_DEAD:
                continue
            for i in buckets.get(c, []):
                if walk(g, s, vocab[i])[0] != M_DEAD:
                    allowed.add(i)
        for name in ("open", "close"):
            if walk(g, s, ADDED[name])[0] != M_DEAD:
                allowed.add(added[name])
    if s[0] == M_DONE:
        allowed.add(added["stop_a"]); allowed.add(added["stop_b"])
    return allowed


# ---- an independent acceptor and a generator ----

def accepts(schema, text):
    """Whole calls, by regular expressions written from the format. `schema` is the parsed form from `make_schema`."""
    call = re.compile(rb"<tool_call>\n<function=([^>\n]*)>\n((?:.|\n)*?)</function>\n</tool_call>", re.S)
    pos = 0
    first = True
    while True:
        if not first:
            if pos == len(text):
                return True
            if text[pos:pos + 1] != b"\n":
                return False
            pos += 1
        m = call.match(text, pos)
        if not m:
            return False
        name, body = m.group(1), m.group(2)
        fns = {f["name"]: f for f in schema}
        if name not in fns:
            return False
        if not body_ok(fns[name], body):
            return False
        pos = m.end()
        first = False


def body_ok(fn, body):
    params = {p["key"]: p for p in fn["params"]}
    seen = set()
    at = 0
    while at < len(body):
        m = re.compile(rb"<parameter=([^>\n]*)>\n").match(body, at)
        if not m:
            return False
        key = m.group(1)
        if key not in params or key in seen:
            return False
        seen.add(key)
        end = body.find(b"</parameter>", m.end())
        if end < 0 or end == m.end() or body[end - 1:end] != b"\n":
            return False
        value = body[m.end():end - 1]
        if body[end + 12:end + 13] != b"\n":
            return False
        if not value_ok(params[key], value):
            return False
        at = end + 13
    return all(p["key"] in seen for p in fn["params"] if p["required"])


def value_ok(p, v):
    if p["type"] == "i":
        return re.fullmatch(rb"-?[0-9]+", v) is not None
    if p["type"] == "b":
        return v in (b"true", b"false")
    if p["type"] == "e":
        return v in p["enum"]
    return not any(x in v for x in PATTERNS)


STRING_PIECES = [b"hello", b" ", b"\n", b"<", b"</para", b"meter>", b"=", b"<p>", b"a>b", b"x\n</parameter",
                 b"</fun", b"1", b"<parameter", b"\n<", b"tool_call", b"/"]


def make_schema(rng):
    fns = []
    names = sorted(set(rng.choice([b"get", b"get_user", b"search", b"cancel", b"book_flight", b"a"])
                       for _ in range(4)))
    for name in names:
        keys = sorted(set(rng.choice([b"id", b"city", b"count", b"flag", b"mode", b"q", b"query"])
                          for _ in range(rng.randint(0, 4))))
        params = []
        for k in keys:
            t = rng.choice("sibe")
            enum = sorted(set(rng.choice([b"fast", b"slow", b"economy", b"eco", b"business"])
                              for _ in range(3))) if t == "e" else []
            params.append({"key": k, "type": t, "required": rng.random() < 0.5, "enum": enum})
        fns.append({"name": name, "params": params})
    text = b""
    for f in fns:
        text += b"F" + f["name"] + b"\n"
        for p in f["params"]:
            text += b"K" + p["type"].encode() + (b"1" if p["required"] else b"0") + p["key"] + b"\n"
            for e in p["enum"]:
                text += b"E" + e + b"\n"
    return fns, text


def gen_value(rng, p):
    if p["type"] == "i":
        return (b"-" if rng.random() < 0.3 else b"") + str(rng.randint(0, 99999)).encode()
    if p["type"] == "b":
        return rng.choice([b"true", b"false"])
    if p["type"] == "e":
        return rng.choice(p["enum"])
    while True:
        v = b"".join(rng.choice(STRING_PIECES) for _ in range(rng.randint(0, 6)))
        if not any(x in v for x in PATTERNS):
            return v


def generate(rng, fns):
    calls = []
    for _ in range(rng.randint(1, 3)):
        f = rng.choice(fns)
        req = [p for p in f["params"] if p["required"]]
        opt = [p for p in f["params"] if not p["required"] and rng.random() < 0.5]
        chosen = req + opt
        rng.shuffle(chosen)
        body = b"".join(b"<parameter=" + p["key"] + b">\n" + gen_value(rng, p) + b"\n</parameter>\n" for p in chosen)
        calls.append(b"<tool_call>\n<function=" + f["name"] + b">\n" + body + b"</function>\n</tool_call>")
    return b"\n".join(calls)


def completes(g, s, depth=400):
    """A bounded search for a way from `s` to DONE, over the bytes the format uses."""
    alphabet = sorted(set(b"".join(g.words)) | set(b"0123456789-\n<>/=x"))
    frontier = [s]
    seen = {s}
    for _ in range(depth):
        nxt = []
        for t in frontier:
            if t[0] == M_DONE:
                return True
            for c in alphabet:
                u = step(g, t, c)
                if u[0] != M_DEAD and u not in seen:
                    seen.add(u)
                    nxt.append(u)
        frontier = nxt
        if not frontier:
            return False
    return False


def vocab_for(rng, outputs):
    """Pieces of real outputs, cut at random points, plus some awkward tokens."""
    pieces = set()
    for out in outputs:
        i = 0
        while i < len(out):
            n = rng.randint(1, 8)
            pieces.add(out[i:i + n])
            i += n
    pieces |= {b"\n", b">\n", b"\n\n", b"</parameter>\n", b"</parameter>", b"=\"", b"==", b" ", b"<", b"</",
               b"<|im_end|>", b"\n</parameter>\nX", b"a", b"true\n", b"7\n", b"-"}
    return sorted(pieces)


def check(seed):
    rng = random.Random(seed)
    problems = 0
    outputs_all = 0
    masks = 0
    for _ in range(12):
        fns, schema = make_schema(rng)
        g = compile_schema(schema)
        assert g is not None, schema
        outputs = [generate(rng, fns) for _ in range(8)]
        vocab = vocab_for(rng, outputs)
        added = {"open": len(vocab), "close": len(vocab) + 1, "stop_a": len(vocab) + 2, "stop_b": len(vocab) + 3}
        for out in outputs:
            outputs_all += 1
            # (1) whole outputs walk to DONE and are accepted
            if walk(g, start(), out)[0] != M_DONE or not accepts(fns, out):
                problems += 1
                print("rejected", out[:120])
            # (2) mutations: the same verdict from both
            for _ in range(5):
                b = bytearray(out)
                op = rng.random()
                at = rng.randrange(len(b) + 1)
                if op < 0.4 and b:
                    del b[min(at, len(b) - 1)]
                elif op < 0.8:
                    b[at:at] = bytes([rng.choice(b"<>/\n=xp0-")])
                else:
                    b[at:at] = rng.choice(PATTERNS)
                mutated = bytes(b)
                a1 = walk(g, start(), mutated)[0] == M_DONE
                a2 = accepts(fns, mutated)
                if a1 != a2:
                    problems += 1
                    print("verdicts differ", a1, a2, mutated[:160])
            # (3), (4), (5) at a sample of prefixes
            for cut in sorted(set(rng.randrange(len(out) + 1) for _ in range(4))):
                s = walk(g, start(), out[:cut])
                if s[0] == M_DEAD:
                    problems += 1
                    print("prefix dead", out[:cut][-60:])
                    continue
                if not completes(g, s):
                    problems += 1
                    print("live state without a completion", s)
                fast = mask_fast(g, vocab, added, s)
                slow = mask_slow(g, vocab, added, s)
                masks += 1
                if fast != slow:
                    problems += 1
                    print("masks differ", s, sorted(fast ^ slow)[:5])
                sample = sorted(i for i in slow if i < len(vocab))
                for i in rng.sample(sample, min(8, len(sample))):
                    if not completes(g, walk(g, s, vocab[i]), depth=200):
                        problems += 1
                        print("allowed token with no completion", vocab[i])
                rest = out[cut:]
                if rest:
                    # the first vocabulary token that is a prefix of the rest must be allowed
                    for i, tok in enumerate(vocab):
                        if tok and rest.startswith(tok) and i not in slow:
                            problems += 1
                            print("a token of the output is refused", tok, rest[:40])
                elif added["stop_a"] not in slow:
                    problems += 1
                    print("end refused after whole calls")
    print(f"seed {seed}: {outputs_all} outputs, {masks} masks compared, problems {problems}")
    return problems


if __name__ == "__main__":
    args = sys.argv[1:]
    seed = int(args[args.index("--seed") + 1]) if "--seed" in args else 0
    if not args or args[0] != "check":
        print(__doc__)
        sys.exit(2)
    sys.exit(1 if check(seed) else 0)
