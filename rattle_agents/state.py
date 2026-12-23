"""rattle_agents/state.py: the three parts that keep what an agent knows.

    KeywordMemory      notes that can be found the moment they are added
    CheckpointStore    saves a state in an order that a crash cannot tear
    MessageBus         numbered messages between agents, so a slow reader loses none
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from ._run import ProgramError, Service, as_bytes, command


# ---- the keyword memory ---------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Hit:
    id: int
    score: int
    text: str


class KeywordMemory(Service):
    """Short notes ranked by the words they share with a question, by BM25 in whole numbers. A note can be found as soon
    as it is added. It lives in memory only, so keep your own copy of the notes if they must outlive the program."""
    PROGRAM = "memory_index"

    def __init__(self, max_memories: int = 1_000_000, workers: int = 4, port: int = 0):
        self._start(port, workers, max_memories)
        self._texts: dict[int, str] = {}

    @classmethod
    def connect(cls, port: int):
        self = super().connect(port)
        self._texts = {}
        return self

    def add(self, text: str) -> int | None:
        """The note's id, or None when the memory is full. A line feed counts as a space."""
        line = text.replace("\n", " ")
        reply = self._ask("A " + line)
        if reply == "F":
            return None
        self._texts[int(reply[2:])] = text
        return int(reply[2:])

    def search(self, question: str, k: int = 5) -> list[Hit]:
        """The best `k` notes, at most 100. `text` is empty for a note that another connection added."""
        fields = [int(x) for x in self._ask(f"Q {k} " + question.replace("\n", " ")).split()[2:]]
        return [Hit(i, score, self._texts.get(i, "")) for i, score in zip(fields[::2], fields[1::2])]


# ---- the checkpoint store -------------------------------------------------------------------------------------------

class CheckpointStore:
    """Saves an agent's state in the file `state` of a folder.

    The order of its system calls is proved: the new file is written and synced before it takes the old one's name, and
    the folder is synced after. What a disk keeps after a power cut is tested, not proved.
    """
    PROGRAM = "checkpoint_store"

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)

    def save(self, state: str | bytes) -> None:
        """Returns once the program has synced the file and then the folder."""
        done = subprocess.run(command(self.PROGRAM), input=as_bytes(state), cwd=self.folder)
        if done.returncode:
            raise OSError(f"the save in {self.folder} did not finish, so it holds the last state or this one")

    def load(self) -> bytes | None:
        """The last saved state, or None before the first save."""
        p = self.folder / "state"
        return p.read_bytes() if p.exists() else None


# ---- the message bus ------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Message:
    number: int
    text: str


class MessageBus(Service):
    """Numbered channels of messages between agents. Each reader keeps its own place and asks for what comes after it, so
    a reader that is slow or away loses nothing. It lives in memory only.

    A channel's count always equals the length of its log, which is proved. Over `max_bytes` a publish is refused, never
    dropped in silence.
    """
    PROGRAM = "message_bus"

    def __init__(self, channels: int = 16, max_bytes: int = 256 * 1024 * 1024, workers: int = 4, port: int = 0):
        self._start(port, workers, channels, max_bytes)

    def publish(self, channel: int, text: str) -> int | None:
        """The message's number in its channel, from 0, or None when the bus is full. The text is one line."""
        reply = self._ask(f"P {channel} {text}")
        return None if reply == "F" else int(reply[2:])

    def read(self, channel: int, start: int = 0, limit: int = 1000) -> list[Message]:
        """The messages from number `start` on, at most `limit` of them and at most 4096."""
        with self._lock:
            head = self._send(f"R {channel} {start} {limit}".encode()).split()
            if head[0] != "M":
                raise ProgramError(f"{self.PROGRAM} answered {head[0]!r}")
            first, count = int(head[1]), int(head[2])
            return [Message(first + k, self._line().decode("utf-8")) for k in range(count)]

    def count(self, channel: int) -> int:
        return int(self._ask(f"N {channel}").split()[1])
