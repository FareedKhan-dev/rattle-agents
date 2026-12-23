"""rattle_agents/prompt.py: the three parts that build a model's prompt.

    ContextPacker    fits a history into a budget, and keeps its start the same from turn to turn
    ChatRenderer     messages to token ids, where text from a message can never become a control token
    Tokenizer        Qwen3.5's tokenizer, which encodes only what was added since the last turn
"""
from __future__ import annotations

import itertools
import json
import struct
from dataclasses import dataclass

from ._run import PipeClient, ProgramError, Reply, as_bytes, batch


# ---- the context packer ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Packed:
    """A packed history. `text` is its canonical JSON, the same bytes for the same history every time."""
    text: str
    over_budget: bool                            # still too long with every old tool output shortened
    moved: bool                                  # the start changed on this turn, so the model reads it again

    @property
    def messages(self) -> list[dict]:
        return json.loads(self.text)


class ContextPacker:
    """Packs a growing message history under a budget of bytes.

    When the history passes `budget`, the oldest tool outputs are shortened in place until it fits in `low`, so many
    turns pass before the start has to change again. No message is ever dropped, and only tool outputs are shortened.
    `cap` is the longest that one tool output may be. Keep one packer for each conversation.
    """
    PROGRAM = "packer"

    def __init__(self, budget: int, low: int | None = None, cap: int | None = None):
        self.budget, self.low = budget, budget * 3 // 4 if low is None else low
        self.cap = budget // 4 if cap is None else cap
        self.cutoff = 0

    def pack(self, messages: list[dict]) -> Packed:
        request = json.dumps({"budget": self.budget, "low": self.low, "cap": self.cap, "cutoff": self.cutoff,
                              "messages": messages}, ensure_ascii=False).encode("utf-8")
        reply = Reply(batch(self.PROGRAM, struct.pack("<Q", len(request)) + request))
        letter = reply.letter()
        if letter == "E":
            raise ValueError({1: "the messages are not JSON", 2: "the request does not have the right shape",
                              3: "a message cannot be written canonically"}[reply.byte()])
        if letter != "P":
            raise ProgramError(f"{self.PROGRAM} answered {letter!r}")
        before, self.cutoff = self.cutoff, reply.number()
        over = reply.number() == 1
        return Packed(reply.take(reply.number()).decode("utf-8"), over, self.cutoff != before)


# ---- the chat renderer ----------------------------------------------------------------------------------------------

NOT_RENDERED = {1: "the messages are not JSON of the right shape", 2: "there is no user message",
                3: "a system message that is not the first, or an unknown role",
                4: "content that is not text, or a tool call that the template cannot render"}


class ChatRenderer(PipeClient):
    """Turns messages into Qwen3.5's prompt ids. A control token comes only from the template itself, so a tool output
    that holds `<|im_end|>` stays plain text."""
    PROGRAM = "chat_renderer"

    def ids(self, messages: list[dict], tools: list[dict] | None = None, generation_prompt: bool = True,
            thinking: bool | None = None) -> list[int]:
        request: dict = {"messages": messages, "add_generation_prompt": generation_prompt}
        if tools:
            request["tools"] = tools
        if thinking is not None:
            request["enable_thinking"] = thinking
        reply = self._pipe.ask(json.dumps(request, ensure_ascii=False).encode("utf-8"))
        letter = reply.letter()
        if letter == "T":
            return reply.ids(reply.number())
        raise ValueError(NOT_RENDERED[reply.byte()] if letter == "X" else "the request is longer than the program takes")


# ---- the tokenizer --------------------------------------------------------------------------------------------------

NOT_ENCODED = {1: "the text is not UTF-8", 2: "the program did not accept the request", 3: "an id is no token",
               4: "too many sessions are open"}


@dataclass(frozen=True)
class Added:
    """What one append changed: how many earlier ids still stand, and the ids after them."""
    stand: int
    new: list[int]
    count: int


class Session:
    """The ids of one conversation whose text only grows. Get one from `Tokenizer.session()`."""

    def __init__(self, tokenizer: "Tokenizer", key: int):
        self._tokenizer, self._key = tokenizer, struct.pack("<Q", key)
        self.ids: list[int] = []

    def append(self, text: str | bytes) -> Added:
        """Add text to the end. Only the text since the last control token is encoded again."""
        reply = self._tokenizer._reply(b"A" + self._key + as_bytes(text), "A")
        stand = reply.number()
        new = reply.ids(reply.number())
        self.ids[stand:] = new
        return Added(stand, new, reply.number())

    def forget(self) -> None:
        """Drop the session, and its text with it."""
        self._tokenizer._reply(b"F" + self._key, "F")


class Tokenizer(PipeClient):
    """Qwen3.5's tokenizer. Its ids equal Hugging Face's in every test."""
    PROGRAM = "tokenizer"

    def __init__(self):
        super().__init__()
        self._keys = itertools.count(1)

    def _reply(self, body: bytes, want: str) -> Reply:
        reply = self._pipe.ask(body)
        letter = reply.letter()
        if letter == want:
            return reply
        raise ValueError(NOT_ENCODED[reply.byte()] if letter == "X" else "the request is longer than the program takes")

    def encode(self, text: str | bytes, markers: bool = True) -> list[int]:
        """With `markers` a control token such as `<|im_end|>` becomes its own id, as in Hugging Face's `encode`. Without
        it, the same characters are encoded as plain text."""
        reply = self._reply(b"E" + bytes([markers]) + as_bytes(text), "I")
        return reply.ids(reply.number())

    def count(self, text: str | bytes, markers: bool = True) -> int:
        return self._reply(b"N" + bytes([markers]) + as_bytes(text), "C").number()

    def decode(self, ids: list[int]) -> str:
        reply = self._reply(b"D" + struct.pack(f"<{len(ids)}I", *ids), "S")
        return reply.take(reply.number()).decode("utf-8", "replace")

    def session(self) -> Session:
        return Session(self, next(self._keys))
