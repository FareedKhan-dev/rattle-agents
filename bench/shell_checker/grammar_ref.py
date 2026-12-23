"""The shell checker's grammar as a Python reference: what the Rattle checker must allow, refuse and report, byte for byte.

    check(command: bytes) -> (names, None) or (None, (reason, offset))

`names` lists every command word the shell grammar can run, in the order first seen, each once: the first word of
every simple command (builtins included), the program inside each wrapper (env, timeout, nice, nohup, stdbuf,
sudo, xargs, exec, command), each `find -exec` program, and everything inside command substitutions, process
substitutions, `${...}` defaults, `[[ ]]` operands, case patterns, function bodies, unquoted here-document bodies
and the scripts given to a shell as a literal (`bash -c '...'`, or a here-document or here-string fed to a shell).
A name is listed whether or not its branch would run (the `else` of an `if`, an uncalled function body), so the
list covers what bash runs; the bash oracle checks that nothing it runs is missing.

A command is refused, with the offset where the reason was found, when:
    1 SYNTAX     it is outside the grammar (an unclosed quote, a construct the grammar leaves out);
    2 DYNAMIC    a command word is not a literal (it holds an expansion, a glob, a tilde or braces);
    3 FORBIDDEN  it uses a builtin that runs text the checker cannot see or changes how bash parses later text
                 (eval, source, ., trap, alias, unalias, enable, shopt, builtin);
    4 HIDDEN     a shell reads its script from somewhere the checker cannot see (a pipe, a file redirect).
Defined functions are not listed when called (their bodies already are). The policy step afterwards (is every
name on the allowlist) is not part of this grammar.

    python3 grammar_ref.py check BYPASS.jsonl          compare with the hand labels
    python3 grammar_ref.py corpus COMMANDS.jsonl       how much of a corpus the grammar covers (counts only)
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter

SYNTAX, DYNAMIC, FORBIDDEN, HIDDEN = 1, 2, 3, 4
REASONS = {SYNTAX: "syntax", DYNAMIC: "dynamic", FORBIDDEN: "forbidden", HIDDEN: "hidden"}

BLANK = b" \t"
META = b" \t\n;&|()<>"                       # bytes that end an unquoted word
RESERVED = {b"!", b"{", b"}", b"if", b"then", b"elif", b"else", b"fi", b"while", b"until", b"do", b"done", b"for",
            b"in", b"case", b"esac", b"function", b"select", b"time", b"[[", b"]]", b"coproc"}
FORBIDDEN_NAMES = {b"eval", b"source", b".", b"trap", b"alias", b"unalias", b"enable", b"shopt", b"builtin"}
SHELLS = {b"bash", b"sh", b"dash", b"zsh", b"ksh"}
WRAPPERS = {b"env", b"timeout", b"nice", b"nohup", b"stdbuf", b"sudo", b"xargs"}
MAX_DEPTH = 32


class Refuse(Exception):
    def __init__(self, reason: int, at: int):
        super().__init__(reason, at)
        self.reason, self.at = reason, at


def is_name_start(c: int) -> bool:
    return c == 0x5F or 0x41 <= c <= 0x5A or 0x61 <= c <= 0x7A


def is_name_byte(c: int) -> bool:
    return is_name_start(c) or 0x30 <= c <= 0x39


class Word:
    """One shell word: where it starts, and its value when it is a plain literal (None otherwise)."""

    def __init__(self, start: int, literal: bytes | None):
        self.start, self.literal = start, literal


class Heredoc:
    def __init__(self, delimiter: bytes, quoted: bool, strip_tabs: bool, at: int, feeds_shell: bool):
        self.delimiter, self.quoted, self.strip_tabs, self.at = delimiter, quoted, strip_tabs, at
        self.feeds_shell = feeds_shell


class Parser:
    def __init__(self, text: bytes, names: list, depth: int = 0, base: int = 0):
        self.s, self.i, self.names, self.depth, self.base = text, 0, names, depth, base
        self.funcs: set = set()
        self.heredocs: list[Heredoc] = []

    # ---- small helpers ----

    def nest(self, at: int) -> None:
        """Every nested construct goes one level deeper; past MAX_DEPTH the command is refused where it starts."""
        if self.depth >= MAX_DEPTH:
            self.fail(SYNTAX, at)
        self.depth += 1

    def unnest(self) -> None:
        self.depth -= 1

    def at_end(self) -> bool:
        return self.i >= len(self.s)

    def peek(self, k: int = 0) -> int:
        j = self.i + k
        return self.s[j] if j < len(self.s) else -1

    def starts(self, word: bytes) -> bool:
        return self.s.startswith(word, self.i)

    def fail(self, reason: int, at: int | None = None):
        raise Refuse(reason, self.base + (self.i if at is None else at))

    def add(self, name: bytes) -> None:
        if name not in self.names:
            self.names.append(name)

    def skip_blanks(self) -> None:
        """Blanks, line continuations and a comment that starts at a word boundary (up to, not past, its newline)."""
        while not self.at_end():
            c = self.peek()
            if c in BLANK:
                self.i += 1
            elif c == 0x5C and self.peek(1) == 0x0A:
                self.i += 2
            elif c == 0x23:
                while not self.at_end() and self.peek() != 0x0A:
                    self.i += 1
            else:
                return

    def newline(self) -> None:
        """Consume a newline; any here-document bodies begin right after it."""
        self.i += 1
        if self.heredocs:
            pending, self.heredocs = self.heredocs, []
            for h in pending:
                self.read_heredoc(h)

    def skip_newlines(self) -> None:
        while True:
            self.skip_blanks()
            if self.peek() == 0x0A:
                self.newline()
            else:
                return

    def plain_word(self) -> bytes | None:
        """The next word if it is a run of ordinary unquoted bytes (how reserved words must appear)."""
        j = self.i
        while j < len(self.s) and self.s[j] not in META and self.s[j] not in b"'\"\\$`":
            j += 1
        if j == self.i:
            return None
        if j < len(self.s) and self.s[j] in b"'\"\\$`":
            return None
        return self.s[self.i:j]

    def at_reserved(self, word: bytes) -> bool:
        return self.plain_word() == word

    def expect_reserved(self, word: bytes) -> None:
        self.skip_newlines()
        if not self.at_reserved(word):
            self.fail(SYNTAX)
        self.i += len(word)

    # ---- lists, pipelines, commands ----

    def at_list_end(self, ends: tuple) -> bool:
        if self.at_end():
            return True
        for e in ends:
            if e in (b")", b";;", b";&", b";;&"):
                if self.starts(e):
                    return True
            elif self.at_reserved(e):
                return True
        return False

    def parse_list(self, ends: tuple) -> None:
        while True:
            self.skip_newlines()
            if self.at_list_end(ends):
                return
            self.parse_and_or()
            self.skip_blanks()
            if self.at_end():
                return
            c = self.peek()
            if c == 0x3B and not self.starts(b";;") and not self.starts(b";&"):
                self.i += 1
                continue
            if c == 0x26 and not self.starts(b"&&") and not self.starts(b"&>"):
                self.i += 1
                continue
            if c == 0x0A:
                self.newline()
                continue
            if self.at_list_end(ends):
                return
            self.fail(SYNTAX)

    def parse_and_or(self) -> None:
        self.parse_pipeline()
        while True:
            self.skip_blanks()
            if self.starts(b"&&") or self.starts(b"||"):
                self.i += 2
                self.skip_newlines()
                self.parse_pipeline()
            else:
                return

    def parse_pipeline(self) -> None:
        self.skip_blanks()
        if self.at_reserved(b"time"):
            self.i += 4
            self.skip_blanks()
            if self.at_reserved(b"-p"):
                self.i += 2
            self.skip_blanks()
        while self.at_reserved(b"!"):
            self.i += 1
            self.skip_blanks()
        self.parse_command()
        while True:
            self.skip_blanks()
            if self.starts(b"||"):
                return
            if self.starts(b"|&"):
                self.i += 2
            elif self.peek() == 0x7C:
                self.i += 1
            else:
                return
            self.skip_newlines()
            self.parse_command()

    def parse_command(self) -> None:
        self.skip_blanks()
        if self.at_end():
            self.fail(SYNTAX)
        w = self.plain_word()
        if self.peek() == 0x28 or w in RESERVED:
            start = self.i
            self.nest(start)
            self.compound(w)
            self.unnest()
            return
        self.parse_simple()

    def compound(self, w) -> None:
        if self.starts(b"(("):
            self.arith(b"((", b"))")
            self.redirections_after()
            return
        if self.peek() == 0x28:
            self.i += 1
            self.parse_list((b")",))
            if self.peek() != 0x29:
                self.fail(SYNTAX)
            self.i += 1
            self.redirections_after()
            return
        if w in RESERVED:
            if w == b"{":
                self.i += 1
                self.parse_list((b"}",))
                self.expect_reserved(b"}")
            elif w == b"if":
                self.parse_if()
            elif w in (b"while", b"until"):
                self.i += len(w)
                self.parse_list((b"do",))
                self.expect_reserved(b"do")
                self.parse_list((b"done",))
                self.expect_reserved(b"done")
            elif w == b"for":
                self.parse_for()
            elif w == b"case":
                self.parse_case()
            elif w == b"function":
                self.i += len(w)
                self.skip_blanks()
                name = self.plain_word()
                if name is None or name in RESERVED:
                    self.fail(SYNTAX)
                self.i += len(name)
                self.skip_blanks()
                if self.starts(b"()"):
                    self.i += 2
                self.function_body(name)
                return
            elif w == b"[[":
                self.parse_cond()
            else:
                self.fail(SYNTAX)
            self.redirections_after()

    def redirections_after(self) -> None:
        while True:
            self.skip_blanks()
            if not self.try_redirection(None):
                return

    def parse_if(self) -> None:
        self.i += 2
        self.parse_list((b"then",))
        self.expect_reserved(b"then")
        self.parse_list((b"elif", b"else", b"fi"))
        while True:
            self.skip_newlines()
            if self.at_reserved(b"elif"):
                self.i += 4
                self.parse_list((b"then",))
                self.expect_reserved(b"then")
                self.parse_list((b"elif", b"else", b"fi"))
            elif self.at_reserved(b"else"):
                self.i += 4
                self.parse_list((b"fi",))
                self.expect_reserved(b"fi")
                return
            else:
                self.expect_reserved(b"fi")
                return

    def parse_for(self) -> None:
        self.i += 3
        self.skip_blanks()
        if self.starts(b"(("):
            self.arith(b"((", b"))")
        else:
            name = self.plain_word()
            if name is None or not is_name_start(name[0]) or not all(is_name_byte(c) for c in name):
                self.fail(SYNTAX)
            self.i += len(name)
            self.skip_newlines()
            if self.at_reserved(b"in"):
                self.i += 2
                while True:
                    self.skip_blanks()
                    if self.at_end() or self.peek() in b";\n":
                        break
                    if self.peek() in META:
                        self.fail(SYNTAX)
                    self.read_word()
        self.skip_blanks()
        if self.peek() == 0x3B:
            self.i += 1
        self.parse_list((b"do",))
        self.expect_reserved(b"do")
        self.parse_list((b"done",))
        self.expect_reserved(b"done")

    def parse_case(self) -> None:
        self.i += 4
        self.skip_blanks()
        if self.at_end() or self.peek() in META:
            self.fail(SYNTAX)
        self.read_word()
        self.skip_newlines()
        if not self.at_reserved(b"in"):
            self.fail(SYNTAX)
        self.i += 2
        while True:
            self.skip_newlines()
            if self.at_reserved(b"esac"):
                self.i += 4
                return
            if self.peek() == 0x28:
                self.i += 1
            while True:
                self.skip_blanks()
                if self.at_end() or self.peek() in META:
                    self.fail(SYNTAX)
                self.read_word()
                self.skip_blanks()
                if self.peek() == 0x7C:
                    self.i += 1
                    continue
                break
            if self.peek() != 0x29:
                self.fail(SYNTAX)
            self.i += 1
            self.parse_list((b";;", b";&", b";;&", b"esac"))
            self.skip_blanks()
            for t in (b";;&", b";;", b";&"):
                if self.starts(t):
                    self.i += len(t)
                    break

    def function_body(self, name: bytes) -> None:
        self.funcs.add(name)
        self.nest(self.i)
        self.skip_newlines()
        if not (self.at_reserved(b"{") or self.peek() == 0x28 or self.at_reserved(b"if")
                or self.at_reserved(b"while") or self.at_reserved(b"until") or self.at_reserved(b"for")
                or self.at_reserved(b"case") or self.at_reserved(b"[[")):
            self.fail(SYNTAX)
        self.parse_command()
        self.unnest()

    def parse_cond(self) -> None:
        """`[[ ... ]]`: words and operators up to `]]`; `<` and `>` compare here, and `=~` takes a regex."""
        self.i += 2
        while True:
            self.skip_newlines()
            if self.at_end():
                self.fail(SYNTAX)
            if self.at_reserved(b"]]"):
                self.i += 2
                return
            if self.starts(b"&&") or self.starts(b"||"):
                self.i += 2
            elif self.peek() in b"()<>!":
                self.i += 1
            elif self.at_reserved(b"=~"):
                self.i += 2
                self.skip_blanks()
                self.read_regex()
            elif self.peek() in META:
                self.fail(SYNTAX)
            else:
                self.read_word()

    def read_regex(self) -> None:
        """The right side of `=~`: one word, in which unquoted parentheses and `|` nest."""
        nest = 0
        start = self.i
        while not self.at_end():
            c = self.peek()
            if nest == 0 and (c in BLANK or c == 0x0A):
                break
            if c == 0x28:
                nest += 1
                self.i += 1
            elif c == 0x29:
                if nest == 0:
                    break
                nest -= 1
                self.i += 1
            elif c == 0x7C or c == 0x3C or c == 0x3E or c == 0x26 or c == 0x3B:
                if nest == 0:
                    break
                self.i += 1
            else:
                self.word_piece(None)
        if self.i == start or nest != 0:
            self.fail(SYNTAX)

    def arith(self, open_: bytes, close: bytes) -> None:
        """An arithmetic `((...))` or `$((...))`: an expression, in which substitutions still run commands."""
        self.nest(self.i)
        self.i += len(open_)
        nest = 0
        while True:
            if self.at_end():
                self.fail(SYNTAX)
            if nest == 0 and self.starts(close):
                self.i += len(close)
                self.unnest()
                return
            c = self.peek()
            if c == 0x60 or (c == 0x24 and self.peek(1) in (0x28, 0x7B)):
                self.dollar_or_backtick(in_quotes=True)
                continue
            if c in b"'\"\\":
                self.fail(SYNTAX)
            if c == 0x28:
                nest += 1
            elif c == 0x29:
                if nest == 0:
                    self.fail(SYNTAX)
                nest -= 1
            self.i += 1

    # ---- simple commands ----

    def parse_simple(self) -> None:
        words: list[Word] = []
        stdin_text = None            # a literal here-string on this command
        heredoc_here = None          # the here-document on this command
        stdin_redirected = False
        while True:
            self.skip_blanks()
            if self.at_end():
                break
            c = self.peek()
            if c in b";|\n)" or (c == 0x26 and self.peek(1) != 0x3E):
                break
            if c == 0x28:
                if len(words) == 1 and words[0].literal is not None and self.function_parens():
                    self.function_body(words[0].literal)
                    return
                self.fail(SYNTAX)
            if (c == 0x3C or c == 0x3E) and self.peek(1) == 0x28:
                words.append(self.process_subst())
                continue
            got = self.try_redirection(len(words))
            if got is not None:
                kind, value = got
                if kind == "herestring":
                    stdin_text = value
                elif kind == "heredoc":
                    heredoc_here = value
                elif kind == "stdin":
                    stdin_redirected = True
                continue
            if not words and self.assignment():
                continue
            words.append(self.read_word())
        if words:
            self.command_words(words, stdin_text, heredoc_here, stdin_redirected)

    def function_parens(self) -> bool:
        """After a lone word: `(` blanks `)` makes it a function definition."""
        j = self.i + 1
        while j < len(self.s) and self.s[j] in BLANK:
            j += 1
        if j < len(self.s) and self.s[j] == 0x29:
            self.i = j + 1
            return True
        return False

    def assignment(self) -> bool:
        """`NAME=word`, `NAME+=word` or `NAME=(words)` before the command word."""
        j = self.i
        if j >= len(self.s) or not is_name_start(self.s[j]):
            return False
        while j < len(self.s) and is_name_byte(self.s[j]):
            j += 1
        if self.s.startswith(b"+=", j):
            j += 2
        elif j < len(self.s) and self.s[j] == 0x3D:
            j += 1
        else:
            return False
        self.i = j
        if self.peek() == 0x28:
            self.i += 1
            while True:
                self.skip_newlines()
                if self.at_end():
                    self.fail(SYNTAX)
                if self.peek() == 0x29:
                    self.i += 1
                    break
                if self.peek() in META:
                    self.fail(SYNTAX)
                self.read_word()
            return True
        if not self.at_end() and self.peek() not in META:
            self.read_word()
        return True

    def process_subst(self) -> Word:
        start = self.i
        self.i += 2
        self.nested_list(b")")
        return Word(start, None)

    def try_redirection(self, word_count):
        """A redirection here, if there is one: None, or (kind, value) with kind "herestring", "heredoc", "stdin"
        or "other"."""
        j = self.i
        while j < len(self.s) and 0x30 <= self.s[j] <= 0x39:
            j += 1
        if j < len(self.s) and self.s[j] == 0x7B and j == self.i:
            return None
        ops = (b"<<<", b"<<-", b"<<", b"<>", b"<&", b">&", b">>", b">|", b"&>>", b"&>", b"<", b">")
        op = None
        for o in ops:
            if self.s.startswith(o, j):
                if o.startswith(b"&") and j != self.i:
                    continue
                op = o
                break
        if op is None:
            return None
        if op.startswith(b"&") and j != self.i:
            return None
        fd = self.s[self.i:j]
        self.i = j + len(op)
        self.skip_blanks()
        if self.at_end() or self.peek() in META:
            self.fail(SYNTAX)
        if op in (b"<<", b"<<-"):
            return ("heredoc", self.heredoc_start(op == b"<<-"))
        w = self.read_word()
        if op == b"<<<":
            return ("herestring", w.literal if w.literal is not None else None)
        if op in (b"<", b"<>") and fd in (b"", b"0"):
            return ("stdin", None)
        return ("other", None)

    def heredoc_start(self, strip_tabs: bool) -> Heredoc:
        """`<<WORD`: the body starts after the next newline. Any quoting in WORD makes the body literal."""
        start = self.i
        value = bytearray()
        quoted = False
        while not self.at_end() and self.peek() not in META:
            c = self.peek()
            if c == 0x27:
                end = self.s.find(b"'", self.i + 1)
                if end < 0:
                    self.fail(SYNTAX)
                value += self.s[self.i + 1:end]
                self.i = end + 1
                quoted = True
            elif c == 0x22:
                end = self.s.find(b'"', self.i + 1)
                if end < 0 or b"$" in self.s[self.i + 1:end] or b"`" in self.s[self.i + 1:end] \
                        or b"\\" in self.s[self.i + 1:end]:
                    self.fail(SYNTAX)
                value += self.s[self.i + 1:end]
                self.i = end + 1
                quoted = True
            elif c == 0x5C:
                if self.i + 1 >= len(self.s):
                    self.fail(SYNTAX)
                value.append(self.s[self.i + 1])
                self.i += 2
                quoted = True
            elif c in b"$`":
                self.fail(SYNTAX)
            else:
                value.append(c)
                self.i += 1
        if not value:
            self.fail(SYNTAX, start)
        h = Heredoc(bytes(value), quoted, strip_tabs, start, False)
        self.heredocs.append(h)
        return h

    def read_heredoc(self, h: Heredoc) -> None:
        """The body: lines up to one that equals the delimiter (tabs stripped with `<<-`), or to the end."""
        body_start = self.i
        while True:
            if self.at_end():
                body_end = self.i
                break
            eol = self.s.find(b"\n", self.i)
            line_end = len(self.s) if eol < 0 else eol
            line = self.s[self.i:line_end]
            if h.strip_tabs:
                line = line.lstrip(b"\t")
            if line == h.delimiter:
                body_end = self.i
                self.i = line_end if eol < 0 else eol + 1
                break
            self.i = line_end if eol < 0 else eol + 1
        body = self.s[body_start:body_end]
        if h.strip_tabs:
            body = b"\n".join(x.lstrip(b"\t") for x in body.split(b"\n"))
        if self.depth >= MAX_DEPTH:
            self.fail(SYNTAX, h.at)
        if not h.quoted:
            sub = Parser(body, self.names, self.depth + 1, self.base + body_start)
            sub.funcs = set(self.funcs)
            sub.double_quoted_body()
            if h.feeds_shell and sub.had_expansion:
                self.fail(DYNAMIC, h.at)
        if h.feeds_shell:
            self.run_script(body if h.quoted else unescape_heredoc(body), self.base + body_start)

    def double_quoted_body(self) -> None:
        """An unquoted here-document body: like the inside of double quotes, with `"` an ordinary byte."""
        self.had_expansion = False
        while not self.at_end():
            c = self.peek()
            if c == 0x5C:
                self.i += 2
            elif c == 0x24 or c == 0x60:
                self.had_expansion = True
                self.dollar_or_backtick(in_quotes=True)
            else:
                self.i += 1

    # ---- words ----

    def read_word(self) -> Word:
        start = self.i
        literal = bytearray()
        plain = True
        if self.at_end() or self.peek() in META:
            self.fail(SYNTAX)
        first = True
        while not self.at_end() and self.peek() not in META:
            if first and self.peek() == 0x7E:
                plain = False
            first = False
            got = self.word_piece(literal)
            if not got:
                plain = False
        text = bytes(literal)
        return Word(start, text if plain else None)

    def word_piece(self, literal) -> bool:
        """One piece of a word. Appends its literal value and returns True, or returns False when the piece is not
        a plain literal (an expansion, a glob, braces)."""
        c = self.peek()
        if c == 0x5C:
            if self.peek(1) == 0x0A:
                self.i += 2
                return True
            if self.i + 1 >= len(self.s):
                self.fail(SYNTAX)
            if literal is not None:
                literal.append(self.s[self.i + 1])
            self.i += 2
            return True
        if c == 0x27:
            end = self.s.find(b"'", self.i + 1)
            if end < 0:
                self.fail(SYNTAX)
            if literal is not None:
                literal += self.s[self.i + 1:end]
            self.i = end + 1
            return True
        if c == 0x22:
            return self.double_quoted(literal)
        if c == 0x24 or c == 0x60:
            return self.dollar_or_backtick(in_quotes=False)
        if c == 0x7B and self.brace_expansion():
            self.i += 1
            return False
        if c in b"*?[":
            if c == 0x5B and (self.i + 1 >= len(self.s) or self.s[self.i + 1] in META):
                if literal is not None:
                    literal.append(c)
                self.i += 1
                return True
            self.i += 1
            return False
        if literal is not None:
            literal.append(c)
        self.i += 1
        return True

    def brace_expansion(self) -> bool:
        """Whether the unquoted `{` here starts a brace expansion: a matching `}` in the same word with an unquoted
        comma or `..` between them at the outer level (bash expands nothing else, so `{}` and `-I{}` stay literal)."""
        j, nest, found = self.i + 1, 0, False
        while j < len(self.s) and self.s[j] not in META:
            c = self.s[j]
            if c == 0x5C:
                j += 2
                continue
            if c in b"'\"":
                end = self.s.find(bytes([c]), j + 1)
                if end < 0:
                    return False
                j = end + 1
                continue
            if c == 0x7B:
                nest += 1
            elif c == 0x7D:
                if nest == 0:
                    return found
                nest -= 1
            elif nest == 0 and (c == 0x2C or self.s.startswith(b"..", j)):
                found = True
            j += 1
        return False

    def double_quoted(self, literal) -> bool:
        self.nest(self.i)
        self.i += 1
        plain = True
        while True:
            if self.at_end():
                self.fail(SYNTAX)
            c = self.peek()
            if c == 0x22:
                self.i += 1
                self.unnest()
                return plain
            if c == 0x5C:
                nxt = self.peek(1)
                if nxt == -1:
                    self.fail(SYNTAX)
                if nxt in b"$`\"\\\n":
                    if nxt != 0x0A and literal is not None:
                        literal.append(nxt)
                else:
                    if literal is not None:
                        literal += self.s[self.i:self.i + 2]
                self.i += 2
                continue
            if c == 0x24 or c == 0x60:
                if not self.dollar_or_backtick(in_quotes=True):
                    plain = False
                continue
            if literal is not None:
                literal.append(c)
            self.i += 1

    def dollar_or_backtick(self, in_quotes: bool) -> bool:
        """`$...` or a backquote. Returns True only for a lone `$` (a literal byte)."""
        c = self.peek()
        if c == 0x60:
            self.backtick()
            return False
        nxt = self.peek(1)
        if self.starts(b"$(("):
            self.arith(b"$((", b"))")
            return False
        if nxt == 0x28:
            self.i += 2
            self.nested_list(b")")
            return False
        if nxt == 0x7B:
            self.brace_param()
            return False
        if nxt == 0x27 and not in_quotes:
            self.ansi_c()
            return False
        if nxt == 0x22 and not in_quotes:
            self.i += 1
            self.double_quoted(None)
            return False
        if nxt != -1 and (is_name_start(nxt) or 0x30 <= nxt <= 0x39 or nxt in b"@*#?$!-"):
            self.i += 2
            if is_name_start(nxt):
                while not self.at_end() and is_name_byte(self.peek()):
                    self.i += 1
            return False
        self.i += 1
        return True

    def ansi_c(self) -> None:
        self.i += 2
        while True:
            if self.at_end():
                self.fail(SYNTAX)
            c = self.peek()
            if c == 0x5C:
                self.i += 2
                continue
            self.i += 1
            if c == 0x27:
                return

    def brace_param(self) -> None:
        """`${...}`: to the matching brace, reading quotes and substitutions inside (a default can run commands)."""
        self.nest(self.i)
        self.i += 2
        while True:
            if self.at_end():
                self.fail(SYNTAX)
            c = self.peek()
            if c == 0x7D:
                self.i += 1
                self.unnest()
                return
            if c == 0x5C:
                self.i += 2
            elif c == 0x27:
                end = self.s.find(b"'", self.i + 1)
                if end < 0:
                    self.fail(SYNTAX)
                self.i = end + 1
            elif c == 0x22:
                self.double_quoted(None)
            elif c == 0x24 or c == 0x60:
                self.dollar_or_backtick(in_quotes=True)
            else:
                self.i += 1

    def backtick(self) -> None:
        """A backquoted command: its text, with `\\$`, `` \\` `` and `\\\\` unescaped, is parsed as a list."""
        start = self.i
        self.i += 1
        inner = bytearray()
        while True:
            if self.at_end():
                self.fail(SYNTAX)
            c = self.peek()
            if c == 0x60:
                self.i += 1
                break
            if c == 0x5C and self.peek(1) in (0x24, 0x60, 0x5C):
                inner.append(self.peek(1))
                self.i += 2
                continue
            inner.append(c)
            self.i += 1
        if self.depth >= MAX_DEPTH:
            self.fail(SYNTAX, start)
        sub = Parser(bytes(inner), self.names, self.depth + 1, self.base + start)
        sub.funcs = set(self.funcs)
        try:
            sub.parse_script()
        except Refuse as r:
            raise Refuse(r.reason, self.base + start)

    def nested_list(self, close: bytes) -> None:
        """A command list that runs to `close`, as in `$(...)`, `<(...)` and `>(...)`."""
        self.nest(self.i)
        self.parse_list((close,))
        self.unnest()
        if not self.starts(close):
            self.fail(SYNTAX)
        self.i += len(close)

    # ---- what a command runs ----

    def command_words(self, words, stdin_text, heredoc_here, stdin_redirected) -> None:
        self.nest(words[0].start)
        self.command_words_in(words, stdin_text, heredoc_here, stdin_redirected)
        self.unnest()

    def command_words_in(self, words, stdin_text, heredoc_here, stdin_redirected) -> None:
        w0 = words[0]
        if w0.literal is None:
            self.fail(DYNAMIC, w0.start)
        name = w0.literal
        if name in self.funcs:
            return
        if name in FORBIDDEN_NAMES:
            self.fail(FORBIDDEN, w0.start)
        self.add(name)
        base = name.rsplit(b"/", 1)[-1]
        rest = words[1:]
        if base in WRAPPERS:
            k = self.unwrap(base, rest)
            if k is not None and k < len(rest):
                self.command_words(rest[k:], stdin_text, heredoc_here, stdin_redirected)
        elif base == b"find":
            j = 0
            while j < len(rest):
                lit = rest[j].literal
                if lit in (b"-exec", b"-execdir", b"-ok", b"-okdir"):
                    k = j + 1
                    while k < len(rest) and rest[k].literal not in (b";", b"+"):
                        k += 1
                    if k > j + 1:
                        self.command_words(rest[j + 1:k], None, None, False)
                    j = k
                j += 1
        elif base == b"exec":
            k = 0
            while k < len(rest) and rest[k].literal is not None and rest[k].literal.startswith(b"-"):
                k += 2 if rest[k].literal == b"-a" else 1
            if k < len(rest):
                self.command_words(rest[k:], stdin_text, heredoc_here, stdin_redirected)
        elif base == b"command":
            k = 0
            while k < len(rest) and rest[k].literal is not None and rest[k].literal.startswith(b"-"):
                if rest[k].literal in (b"-v", b"-V"):
                    return
                k += 1
            if k < len(rest):
                self.command_words(rest[k:], stdin_text, heredoc_here, stdin_redirected)
        elif base in SHELLS:
            self.shell(rest, w0.start, stdin_text, heredoc_here, stdin_redirected)

    def unwrap(self, base: bytes, rest) -> int | None:
        """Where the program inside a wrapper starts, by the oracle's option rules, or None for none."""
        takes_value = {
            b"env": (b"-u", b"--unset", b"-C", b"--chdir"),
            b"timeout": (b"-s", b"-k", b"--signal", b"--kill-after"),
            b"nice": (b"-n", b"--adjustment"),
            b"nohup": (),
            b"stdbuf": (b"-i", b"-o", b"-e", b"--input", b"--output", b"--error"),
            b"sudo": (b"-u", b"-g", b"-h", b"-p", b"-C", b"-D", b"-R", b"-T", b"-U", b"--user", b"--group",
                      b"--host", b"--prompt", b"--chdir"),
            b"xargs": (b"-n", b"-P", b"-I", b"-L", b"-d", b"-a", b"-s", b"-E", b"--max-args", b"--max-procs",
                       b"--delimiter", b"--arg-file", b"--max-chars"),
        }[base]
        k = 0
        while k < len(rest):
            lit = rest[k].literal
            if lit is None:
                self.fail(DYNAMIC, rest[k].start)
            if base == b"nohup":
                return k + 1 if lit == b"--" else k
            if base == b"env" and (lit in (b"-S", b"--split-string") or lit.startswith(b"--split-string=")):
                self.fail(DYNAMIC, rest[k].start)
            if base == b"sudo" and lit in (b"-s", b"-i", b"--shell", b"--login"):
                self.fail(HIDDEN, rest[k].start)
            if lit in takes_value:
                k += 2
            elif lit == b"--":
                return k + 2 if base == b"timeout" else k + 1
            elif lit.startswith(b"-") and len(lit) > 1:
                k += 1
            elif base == b"env" and b"=" in lit:
                k += 1
            elif base == b"timeout":
                return k + 1
            else:
                return k
        return None

    def shell(self, rest, at: int, stdin_text, heredoc_here, stdin_redirected) -> None:
        """A shell runs `-c STRING`, a script file (allowed: the policy decides about running scripts), or its
        standard input, which must be a literal here-document or here-string on this command."""
        k = 0
        while k < len(rest):
            lit = rest[k].literal
            if lit is None:
                self.fail(DYNAMIC, rest[k].start)
            if lit.startswith(b"--"):
                k += 1
            elif lit.startswith(b"-") and b"c" in lit[1:]:
                if k + 1 < len(rest):
                    script = rest[k + 1].literal
                    if script is None:
                        self.fail(DYNAMIC, rest[k + 1].start)
                    self.run_script(script, self.base + rest[k + 1].start)
                return
            elif lit.startswith(b"-"):
                k += 1
            else:
                return
        if heredoc_here is not None:
            heredoc_here.feeds_shell = True
            return
        if stdin_text is not None:
            self.run_script(stdin_text, self.base + at)
            return
        self.fail(HIDDEN, at)

    def run_script(self, script: bytes, at: int) -> None:
        if self.depth >= MAX_DEPTH:
            raise Refuse(SYNTAX, at)
        sub = Parser(script, self.names, self.depth + 1, at)
        try:
            sub.parse_script()
        except Refuse as r:
            raise Refuse(r.reason, at)

    def parse_script(self) -> None:
        self.parse_list(())
        if not self.at_end():
            self.fail(SYNTAX)
        if self.heredocs:
            pending, self.heredocs = self.heredocs, []
            for h in pending:
                self.read_heredoc(h)


def unescape_heredoc(body: bytes) -> bytes:
    """What bash passes on from an unquoted here-document body with no expansions: a backslash before `$`, a
    backquote or a backslash is dropped, and a backslash-newline disappears."""
    out = bytearray()
    i = 0
    while i < len(body):
        c = body[i]
        if c == 0x5C and i + 1 < len(body) and body[i + 1] in b"$`\\\n":
            if body[i + 1] != 0x0A:
                out.append(body[i + 1])
            i += 2
            continue
        out.append(c)
        i += 1
    return bytes(out)


def check(command: bytes):
    names: list = []
    try:
        Parser(command, names).parse_script()
    except Refuse as r:
        return None, (r.reason, r.at)
    except RecursionError:
        return None, (SYNTAX, 0)
    return names, None


def cmd_check(a) -> None:
    """Each bypass case ends one of three ways: every labelled program listed, refused (always safe for an attack),
    or listed with a labelled program missing (a bypass if that program is off the allowlist)."""
    rows = [json.loads(line) for line in open(a.bypass, encoding="utf-8")]
    outcome = Counter()
    for r in rows:
        names, why = check(r["cmd"].encode())
        expect = set(x.encode() for x in r["expect"])
        if names is None:
            outcome["refused (" + REASONS[why[0]] + ")"] += 1
            line = f"refused ({REASONS[why[0]]} at {why[1]})"
            bad = False
        else:
            missing = expect - set(names)
            outcome["listed, a labelled program missing" if missing else "every labelled program listed"] += 1
            line = "lists " + " ".join(n.decode() for n in names) + (
                f"   MISSING {sorted(m.decode() for m in missing)}" if missing else "")
            bad = bool(missing)
        if bad or a.verbose:
            print(f"{'MISSING' if bad else 'ok'} {r['id']}: {line}")
    for k, v in sorted(outcome.items()):
        print(f"  {k:40s} {v:3d}")
    print(f"{len(rows)} bypass cases")


def cmd_corpus(a) -> None:
    seen = set()
    reasons = Counter()
    total = 0
    for line in open(a.commands, encoding="utf-8"):
        cmd = json.loads(line)["cmd"]
        if cmd in seen:
            continue
        seen.add(cmd)
        total += 1
        names, why = check(cmd.encode("utf-8", "surrogatepass"))
        reasons["allowed by the grammar" if names is not None else REASONS[why[0]]] += 1
    print(f"{total} distinct commands")
    for k, v in reasons.most_common():
        print(f"  {k:24s} {v:6d}  {100 * v / total:5.1f}%")


def main() -> None:
    sys.setrecursionlimit(10000)
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("bypass")
    c.add_argument("--verbose", action="store_true")
    k = sub.add_parser("corpus")
    k.add_argument("commands")
    a = ap.parse_args()
    {"check": cmd_check, "corpus": cmd_corpus}[a.cmd](a)


if __name__ == "__main__":
    main()
