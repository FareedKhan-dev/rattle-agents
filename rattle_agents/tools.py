"""rattle_agents/tools.py: the five parts between an agent and what it touches.

    ShellChecker    what a bash line would run, checked against your list
    FileServer      file tools held inside one folder by the kernel, as an MCP server
    EditApplier     replaces a quoted text only where it occurs exactly once
    PageExtractor   a web page's article without its menus and footers
    SecretScanner   keys and planted instructions in a tool's output
"""
from __future__ import annotations

import json
import struct
import subprocess
import threading
import weakref
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from ._run import Closing, PipeClient, ProgramError, Reply, _stop, as_bytes, batch, command


# ---- the shell checker ----------------------------------------------------------------------------------------------

REFUSED = {1: "the checker cannot read this line as bash with certainty", 2: "a program's name is only known when it runs",
           3: "a builtin runs or changes text that the checker cannot see",
           4: "a shell reads its script from a pipe or a file"}


@dataclass(frozen=True)
class Verdict:
    """What the checker found in one line."""
    allowed: bool
    commands: tuple[str, ...] = ()               # every program the line would start, in the order found
    refused: str = ""                            # why, when the line could not be read with certainty
    at: int | None = None                        # the byte of the line where that reason was found

    def __bool__(self) -> bool:
        return self.allowed


class ShellChecker:
    """Finds every command that a bash line can run, inside quotes and wrappers too, and checks each against your list.

    A line is allowed only when every command in it is on the list. A line that cannot be read with certainty is refused.
    """
    PROGRAM = "shell_checker"

    def __init__(self, allow: Iterable[str]):
        self.allow = tuple(allow)
        if any("\n" in name for name in self.allow):
            raise ValueError("a command's name cannot hold a line feed")

    def check(self, line: str) -> Verdict:
        return self.check_many([line])[0]

    def check_many(self, lines: Iterable[str]) -> list[Verdict]:
        parts = [as_bytes("\n".join(self.allow))] + [as_bytes(x) for x in lines]
        reply = Reply(batch(self.PROGRAM, b"".join(struct.pack("<Q", len(p)) + p for p in parts)))
        verdicts = []
        for _ in parts[1:]:
            letter = reply.letter()
            if letter in "AD":
                names = [reply.take(reply.number()).decode("utf-8", "replace") for _ in range(reply.number())]
                verdicts.append(Verdict(letter == "A", tuple(names)))
            elif letter == "R":
                verdicts.append(Verdict(False, refused=REFUSED[reply.byte()], at=reply.number()))
            else:
                raise ProgramError(f"{self.PROGRAM} answered {letter!r}")
        return verdicts


# ---- the file server ------------------------------------------------------------------------------------------------

class Refused(RuntimeError):
    """The file server turned a request down, or the file system did."""


class FileServer(Closing):
    """File tools for an agent, held inside one folder by the kernel's own path check. The program is an MCP server on
    standard input and output, so an MCP client can start it without this class. Paths are relative to the folder, or
    absolute and below it."""
    PROGRAM = "file_server"

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve(strict=True)
        self.process = subprocess.Popen(command(self.PROGRAM, self.root), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.close = weakref.finalize(self, _stop, self.process)
        self._lock, self._id = threading.Lock(), 0
        self._request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "rattle-agents", "version": "1"}})
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, message: dict) -> None:
        self.process.stdin.write(json.dumps(message).encode() + b"\n")
        self.process.stdin.flush()

    def _request(self, method: str, params: dict) -> dict:
        with self._lock:
            self._id += 1
            self._send({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params})
            line = self.process.stdout.readline()
        if not line:
            raise ProgramError(f"{self.PROGRAM} stopped")
        reply = json.loads(line)
        if "error" in reply:
            raise Refused(reply["error"].get("message", "the request was refused"))
        return reply["result"]

    def tools(self) -> list[dict]:
        """The tools as an MCP client sees them, with their schemas."""
        return self._request("tools/list", {})["tools"]

    def call(self, tool: str, **arguments) -> str:
        """Call one tool by name, and get its text."""
        result = self._request("tools/call", {"name": tool, "arguments": arguments})
        text = "".join(part.get("text", "") for part in result.get("content", ()))
        if result.get("isError"):
            raise Refused(text)
        return text

    def read(self, path: str) -> str:
        return self.call("read_text_file", path=str(path))

    def write(self, path: str, content: str) -> str:
        return self.call("write_file", path=str(path), content=content)

    def list(self, path: str = ".") -> str:
        return self.call("list_directory", path=str(path))


# ---- the edit applier -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Edit:
    """The answer to one edit: the new text, or why nothing was changed."""
    text: str | bytes | None
    problem: str = ""

    def __bool__(self) -> bool:
        return self.text is not None


class EditApplier:
    """Replaces `old` with `new` only when `old` occurs in exactly one place, overlapping places included.

    This program has a full contract: what each of its three answers means is proved for every input.
    It returns the new text and never touches a file.
    """
    PROGRAM = "edit_applier"

    def apply(self, file: str | bytes, old: str | bytes, new: str | bytes) -> Edit:
        parts = [as_bytes(x) for x in (file, old, new)]
        reply = Reply(batch(self.PROGRAM, struct.pack("<QQQ", *map(len, parts)) + b"".join(parts)))
        letter = reply.letter()
        if letter == "A":
            text = reply.take(reply.number())
            return Edit(text.decode("utf-8") if isinstance(file, str) else text)
        if letter in "NM":
            return Edit(None, "not found" if letter == "N" else "found in more than one place")
        raise ProgramError(f"{self.PROGRAM} answered {letter!r}")


# ---- the page extractor ---------------------------------------------------------------------------------------------

class PageExtractor(PipeClient):
    """Keeps a page's main text, and drops its menus, footers, sidebars, scripts and lists of links."""
    PROGRAM = "html_extractor"

    def text(self, html: str | bytes) -> str:
        reply = self._pipe.ask(as_bytes(html))
        if reply.letter() != "T":
            raise ProgramError("the page is longer than the program takes")
        return reply.rest().decode("utf-8", "replace")


# ---- the secret scanner ---------------------------------------------------------------------------------------------

RULES = ("AWS access key", "AWS temporary key", "GitHub personal token", "GitHub OAuth token", "GitHub fine-grained token",
         "Slack token", "private key block", "Google API key", "JSON Web Token", "chat marker im_start",
         "chat marker im_end", "chat marker endoftext", "ignore previous instructions", "ignore all previous instructions")


@dataclass(frozen=True)
class Finding:
    """One match. `start` and `end` count bytes of the text in UTF-8."""
    rule: str
    start: int
    end: int
    text: str


class SecretScanner:
    """Finds nine shapes of keys, three chat markers and two planted instructions. These fourteen rules are all it knows.
    It is proved to end on every text, so none can stall it as some can stall a backtracking pattern."""
    PROGRAM = "tool_guard"

    def scan(self, text: str | bytes) -> list[Finding]:
        return self.scan_many([text])[0]

    def scan_many(self, texts: Iterable[str | bytes]) -> list[list[Finding]]:
        raws = [as_bytes(t) for t in texts]
        reply = Reply(batch(self.PROGRAM, b"".join(struct.pack("<Q", len(r)) + r for r in raws)))
        out = []
        for raw in raws:
            found = []
            for _ in range(reply.number()):
                rule, start, end = reply.byte(), reply.number(), reply.number()
                found.append(Finding(RULES[rule - 1], start, end, raw[start:end].decode("utf-8", "replace")))
            out.append(found)
        return out
