"""rattle_agents/calls.py: the four parts that handle a model's tool calls.

    StreamParser    reports a tool call the moment it is complete, while the model is still writing
    Dispatcher      runs independent calls at the same time, and each dependent call after what it waits for
    ResultCache     finds a stored result however the call's JSON is spelled
    GrammarMasks    the tokens that keep a model's output a valid tool call
"""
from __future__ import annotations

import json
import struct
import subprocess
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from ._run import PipeClient, ProgramError, Service, _stop, as_bytes, command


# ---- the streaming parser -------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ToolCall:
    """One call, as the model wrote it. `start` and `end` count bytes of the stream."""
    name: str
    arguments: dict[str, str]
    start: int
    end: int


class StreamParser:
    """Reads a model's output as it streams, and reports each tool call as soon as its `</function>` arrives.

    The calls are the ones Qwen3.5's chat template writes: `<tool_call>`, `<function=NAME>`, then `<parameter=KEY>` for
    each argument. A call that breaks the format is counted in `broken` and read as text.
    """
    PROGRAM = "stream_calls"

    def __init__(self, thinking: bool = False):
        self.thinking = thinking                 # True when the stream starts inside the model's thinking
        self.broken = 0
        self.ended_in = ""                       # after the stream: "text", "thinking", or "a call" that was cut off

    def calls(self, pieces: Iterable[str | bytes]) -> Iterator[ToolCall]:
        """Feed the pieces of a stream as they arrive, and get each call the moment the program reports it."""
        process = subprocess.Popen(command(self.PROGRAM), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        seen, failed = bytearray(), []

        def feed() -> None:
            try:
                process.stdin.write(b"T" if self.thinking else b"N")
                for piece in pieces:
                    seen.extend(as_bytes(piece))
                    process.stdin.write(as_bytes(piece))
                    process.stdin.flush()
            except Exception as e:               # noqa: BLE001  raised again below, in the caller's thread
                failed.append(e)
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass

        def take(shape: str) -> tuple:
            raw = process.stdout.read(struct.calcsize(shape))
            if len(raw) != struct.calcsize(shape):
                raise failed[0] if failed else ProgramError(f"{self.PROGRAM} stopped")
            return struct.unpack(shape, raw)

        threading.Thread(target=feed, daemon=True).start()
        try:
            while True:
                letter = take("<c")[0]
                if letter == b"C":
                    start, end, name_from, name_to, count = take("<QQQQQ")
                    arguments = {}
                    for _ in range(count):
                        key_from, key_to, value_from, value_to, _kind = take("<QQQQB")
                        arguments[seen[key_from:key_to].decode("utf-8", "replace")] = (
                            seen[value_from:value_to].decode("utf-8", "replace"))
                    yield ToolCall(seen[name_from:name_to].decode("utf-8", "replace"), arguments, start, end)
                elif letter == b"X":
                    take("<QQ")
                    self.broken += 1
                else:
                    _length, state = take("<QB")
                    self.ended_in = ("text", "thinking", "a call")[state]
                    break
            if failed:
                raise failed[0]
        finally:
            _stop(process)


# ---- the dispatcher -------------------------------------------------------------------------------------------------

class Dispatcher(Service):
    """Sends one step's tool calls to their tool servers: every ready call at once, each dependent call after the calls
    it waits for. The tools are servers on 127.0.0.1 that answer one line with one line. It runs no tool itself.

    `timeout` is in seconds, and 0 means none.
    """
    PROGRAM = "dispatcher"

    def __init__(self, workers: int = 4, timeout: int = 60, port: int = 0):
        self._start(port, workers, timeout)

    def run(self, calls: list[dict]) -> list[dict]:
        """Each call is `{"id", "port", "line"}`, and `"after"` lists the ids it waits for. At most 64 calls a batch.
        The results come in the batch's order, with a `"reply"` or an `"error"` each."""
        return json.loads(self._ask("B " + json.dumps(calls)))["results"]


# ---- the result cache -----------------------------------------------------------------------------------------------

class ResultCache(Service):
    """Remembers tool results. Its key is the whole call in one canonical spelling, compared in full, so the order of the
    keys, the spacing, and `1` against `1.0` make no difference. Use it only for calls whose answer cannot change."""
    PROGRAM = "memo_cache"

    def __init__(self, max_bytes: int = 256 * 1024 * 1024, workers: int = 4, port: int = 0):
        self._start(port, workers, max_bytes)

    def get(self, call, default=None):
        """The stored result of a call (any JSON value), or `default`."""
        return self.get_text(json.dumps(call), default)

    def get_text(self, call_json: str, default=None):
        """The same, for a call that is JSON text already."""
        reply = self._ask("G " + call_json)
        return json.loads(reply[2:]) if reply[0] == "H" else default

    def put(self, call, result) -> bool:
        """Store a result. False when the call has one already, or when the cache is full."""
        return self._ask("P " + json.dumps([call, result])) == "S"

    def size(self) -> tuple[int, int]:
        """How many entries, and how many bytes."""
        entries, held = self._ask("N").split()[1:]
        return int(entries), int(held)


# ---- the grammar masks ----------------------------------------------------------------------------------------------

LOGITS = 248320                                  # how many token ids Qwen3.5 gives a score to
KINDS = {"string": b"s", "integer": b"i", "boolean": b"b"}


class Mask:
    """One bit for each token id: 1 when the token may come next."""

    def __init__(self, bits: bytes):
        self.bits = bits

    def __contains__(self, token_id: int) -> bool:
        return bool(self.bits[token_id >> 3] >> (token_id & 7) & 1)

    def __len__(self) -> int:
        return sum(b.bit_count() for b in self.bits)

    def ids(self) -> list[int]:
        return [i for i in range(8 * len(self.bits)) if i in self]


class GrammarMasks(PipeClient):
    """For a set of tools, the tokens that keep a model's output a valid tool call in Qwen3.5's format.

    A parameter is a string, an integer, a boolean or one of a list of words.
    """
    PROGRAM = "grammar_masks"

    def __init__(self, tools: list[dict], width: int = LOGITS):
        super().__init__()
        self.schema, self.width = self._lines(tools), width

    @staticmethod
    def _lines(tools: list[dict]) -> bytes:
        """The tools as the lines that the program reads, everything sorted by its bytes."""
        lines = []
        for f in sorted((t.get("function", t) for t in tools), key=lambda f: f["name"].encode()):
            lines.append(b"F" + f["name"].encode())
            shape = f.get("parameters") or {}
            for key, spec in sorted(shape.get("properties", {}).items(), key=lambda item: item[0].encode()):
                words = sorted({w.encode() for w in spec.get("enum", ())})
                kind = b"e" if words else KINDS.get(spec.get("type"))
                if kind is None:
                    raise ValueError(f"{f['name']}.{key} is a {spec.get('type')}, and the masks know strings, integers, "
                                     "booleans and enums")
                lines.append(b"K" + kind + (b"1" if key in shape.get("required", ()) else b"0") + key.encode())
                lines += [b"E" + w for w in words]
        return b"".join(line + b"\n" for line in lines)

    def _reply(self, head: bytes, text: str | bytes):
        return self._pipe.ask(head + struct.pack("<Q", len(self.schema)) + self.schema + as_bytes(text))

    def mask(self, so_far: str | bytes) -> Mask:
        """The tokens that may follow the text the model has written so far."""
        reply = self._reply(b"M" + struct.pack("<Q", self.width), so_far)
        if reply.letter() == "M":
            return Mask(reply.rest())
        raise ValueError({1: "the text is not the start of a valid call", 3: "the program refuses these tools"}.get(
            reply.byte(), "the program refuses the request"))

    def can_continue(self, text: str | bytes) -> bool:
        """Whether a text is still the start of a valid call."""
        reply = self._reply(b"M" + struct.pack("<Q", self.width), text)
        return reply.letter() == "M"

    def is_whole(self, text: str | bytes) -> bool:
        """Whether a text is one or more complete calls and nothing else."""
        reply = self._reply(b"A", text)
        return reply.letter() == "A" and reply.byte() == 1
