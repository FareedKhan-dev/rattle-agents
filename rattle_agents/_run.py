"""rattle_agents/_run.py: start a proved program and speak its protocol.

Nothing on this side is proved. It is ordinary Python that frames requests and reads replies, and tests/ checks it
against every program.
"""
from __future__ import annotations

import functools
import os
import platform
import socket
import struct
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path

HERE = Path(__file__).resolve().parent
TABLE = HERE / "tables" / "qwen35.bin"

# In the README's order, from the tools that an agent touches back to the state it keeps
PROGRAMS = ("shell_checker", "file_server", "edit_applier", "html_extractor", "tool_guard", "stream_calls", "dispatcher",
            "memo_cache", "grammar_masks", "packer", "chat_renderer", "tokenizer", "request_queue", "kv_router",
            "budget_gateway", "memory_index", "checkpoint_store", "message_bus")
READ_THE_TABLE = {"grammar_masks", "chat_renderer", "tokenizer"}


class NotSupported(RuntimeError):
    """The programs run on x86-64 Linux with AVX2, and nowhere else."""


class ProgramError(RuntimeError):
    """A program stopped, or answered something that its protocol does not have."""


# ---- finding a program ----------------------------------------------------------------------------------------------

@functools.lru_cache(maxsize=1)
def check_machine() -> None:
    """Say plainly that this machine cannot run the programs, before the system gives a stranger error."""
    if sys.platform != "linux" or platform.machine().lower() not in ("x86_64", "amd64"):
        raise NotSupported(f"the programs run on x86-64 Linux, and this is {platform.system()} on {platform.machine()}")
    if " avx2" not in Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace"):
        raise NotSupported("the programs need a processor with AVX2")


def path(name: str) -> str:
    """Where a program is, ready to run. RATTLE_AGENTS_BIN names another folder, such as one you built yourself."""
    if name not in PROGRAMS:
        raise ValueError(f"no program is called {name}, the names are {', '.join(PROGRAMS)}")
    check_machine()
    p = Path(os.environ.get("RATTLE_AGENTS_BIN") or HERE / "bin") / name
    if not p.is_file():
        raise FileNotFoundError(f"{p} is missing")
    if not os.access(p, os.X_OK):
        p.chmod(p.stat().st_mode | 0o755)       # a copy through a zip file or another system can lose this bit
    return str(p)


def command(name: str, *args) -> list[str]:
    """The command line of a program. Three of them read the tokenizer's table on descriptor 3."""
    if name in READ_THE_TABLE:
        return ["/bin/sh", "-c", 'exec "$0" 3< "$1"', path(name), str(TABLE)]
    return [path(name), *map(str, args)]


def as_bytes(text: str | bytes) -> bytes:
    return text.encode("utf-8") if isinstance(text, str) else bytes(text)


# ---- one process a batch: these programs read all of their input before they answer ---------------------------------

def batch(name: str, data: bytes) -> bytes:
    done = subprocess.run(command(name), input=data, stdout=subprocess.PIPE)
    if done.returncode:
        raise ProgramError(f"{name} stopped with exit code {done.returncode}")
    return done.stdout


class Reply:
    """The bytes of a reply, taken off in order. Numbers are 8 bytes, least significant first."""

    def __init__(self, data: bytes):
        self.data, self.at = data, 0

    def take(self, n: int) -> bytes:
        got = self.data[self.at:self.at + n]
        if len(got) != n:
            raise ProgramError(f"the reply ends early, at byte {len(self.data)}")
        self.at += n
        return got

    def letter(self) -> str:
        return self.take(1).decode("latin-1")

    def byte(self) -> int:
        return self.take(1)[0]

    def number(self) -> int:
        return struct.unpack("<Q", self.take(8))[0]

    def ids(self, n: int) -> list[int]:
        return list(struct.unpack(f"<{n}I", self.take(4 * n)))

    def rest(self) -> bytes:
        return self.take(len(self.data) - self.at)


# ---- one process kept open: these programs answer each request as it arrives ----------------------------------------

def _stop(process: subprocess.Popen) -> None:
    """End a program that this client started. Closing its input is enough for the ones that read a pipe."""
    if process.stdin:
        try:
            process.stdin.close()
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass
    if process.poll() is None:
        process.kill()
    process.wait()
    if process.stdout:
        process.stdout.close()


class Pipe:
    """Requests and replies over standard input and output, each framed by its 8-byte length."""

    def __init__(self, name: str):
        self.name = name
        self.process = subprocess.Popen(command(name), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self._lock = threading.Lock()
        self.close = weakref.finalize(self, _stop, self.process)

    def _exactly(self, n: int) -> bytes:
        got = self.process.stdout.read(n)
        if len(got) != n:
            raise ProgramError(f"{self.name} stopped")
        return got

    def ask(self, body: bytes) -> Reply:
        with self._lock:                         # one request at a time, so threads can share the program
            try:
                self.process.stdin.write(struct.pack("<Q", len(body)) + body)
                self.process.stdin.flush()
            except (OSError, ValueError) as e:
                raise ProgramError(f"{self.name} is closed") from e
            return Reply(self._exactly(struct.unpack("<Q", self._exactly(8))[0]))


class Closing:
    """`with` and `close()` for the classes that keep a program running."""

    def close(self) -> None:
        raise NotImplementedError

    def __enter__(self):
        return self

    def __exit__(self, *_) -> None:
        self.close()


class PipeClient(Closing):
    PROGRAM = ""

    def __init__(self):
        self._pipe = Pipe(self.PROGRAM)

    def close(self) -> None:
        self._pipe.close()


# ---- a server on 127.0.0.1: one line a request, one line a reply ----------------------------------------------------

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Service(Closing):
    """A server program, and one connection to it.

    `workers` is how many connections the program serves at the same time. Start the program once, then let every other
    process or thread reach it with `connect(port)`, a connection each.
    """
    PROGRAM = ""

    def _start(self, port: int, *args) -> None:
        self.port = port or free_port()
        self.process = subprocess.Popen(command(self.PROGRAM, self.port, *args))
        self._stopper = weakref.finalize(self, _stop, self.process)
        end = time.monotonic() + 10
        while True:
            try:
                return self._open()
            except OSError:
                if self.process.poll() is not None or time.monotonic() > end:
                    raise ProgramError(f"{self.PROGRAM} did not start on port {self.port}") from None
                time.sleep(0.01)

    def _open(self) -> None:
        self._socket = socket.create_connection(("127.0.0.1", self.port), timeout=60)
        self._socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._file = self._socket.makefile("rb")
        self._lock = threading.Lock()

    @classmethod
    def connect(cls, port: int):
        """Another connection to a program that is already running."""
        self = cls.__new__(cls)
        self.port, self.process = port, None
        self._open()
        return self

    def _line(self) -> bytes:
        line = self._file.readline()
        if not line.endswith(b"\n"):
            raise ProgramError(f"{self.PROGRAM} closed the connection")
        return line[:-1]

    def _ask(self, line: str | bytes) -> str:
        raw = as_bytes(line)
        if b"\n" in raw:
            raise ValueError("a request is one line, so its text cannot hold a line feed")
        with self._lock:
            return self._send(raw)

    def _send(self, raw: bytes) -> str:
        try:
            self._socket.sendall(raw + b"\n")
        except OSError as e:
            raise ProgramError(f"{self.PROGRAM} is closed") from e
        reply = self._line().decode("utf-8")
        if reply == "?":
            raise ProgramError(f"{self.PROGRAM} did not accept {raw[:80]!r}")
        return reply

    def close(self) -> None:
        self._file.close()
        self._socket.close()
        if self.process is not None:
            self._stopper()
