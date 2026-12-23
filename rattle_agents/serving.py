"""rattle_agents/serving.py: the three parts between many agents and the model servers.

    FairQueue         the request whose program has used the model least goes first
    CacheRouter       sends a request to the replica that has already read the start of its prompt
    SpendingGateway   reserves a call's cost before the call, so requests in flight cannot pass a cap together
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass

from ._run import Service


# ---- the fair queue -------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Request:
    id: int
    program: int
    payload: str


class FairQueue(Service):
    """Model requests wait here, and the one whose program has used the model least so far is taken first.

    A program is an agent, a user or a tenant, numbered from 0. `used` is what a request cost the model, in any unit.
    """
    PROGRAM = "request_queue"

    def __init__(self, programs: int, max_waiting: int = 10_000, workers: int = 4, port: int = 0):
        self._start(port, workers, programs, max_waiting)

    def submit(self, program: int, payload: str) -> int | None:
        """The request's id, or None when `max_waiting` requests wait already."""
        reply = self._ask(f"S {program} {payload}")
        return None if reply == "F" else int(reply[2:])

    def take(self) -> Request | None:
        """The next request for a model server, or None when none waits."""
        reply = self._ask("T")
        if reply == "E":
            return None
        _, number, program, payload = reply.split(" ", 3)
        return Request(int(number), int(program), payload)

    def done(self, request: int, used: int) -> bool:
        return self._ask(f"D {request} {used}") == "K"

    def cancel(self, request: int) -> bool:
        return self._ask(f"C {request}") == "K"

    def counts(self) -> dict[str, int]:
        return dict(zip(("waiting", "running", "done", "cancelled", "accepted"), map(int, self._ask("L").split()[1:])))


# ---- the cache-aware router -----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Route:
    replica: int
    matched: int                                 # how many leading blocks that replica was last given


class CacheRouter(Service):
    """Picks the model replica for each request: the one that was last given the longest start of its prompt, unless it
    has over `slack` requests more in flight than the quietest one.

    A prompt arrives as one hash for each block of sixteen tokens, from `blocks(ids)`, so the router never sees text.
    """
    PROGRAM = "kv_router"

    def __init__(self, replicas: int, slack: int = 2, max_entries: int = 1_000_000, workers: int = 4, port: int = 0):
        self._start(port, workers, replicas, max_entries, slack)

    @staticmethod
    def blocks(ids: list[int], size: int = 16) -> list[int]:
        """One hash a block, and each covers everything before it. A last block that is not full is left out."""
        out, h = [], b""
        for i in range(0, len(ids) - size + 1, size):
            h = hashlib.blake2b(h + struct.pack(f"<{size}I", *ids[i:i + size]), digest_size=8).digest()
            out.append(int.from_bytes(h, "big") >> 1)
        return out

    def route(self, blocks: list[int]) -> Route:
        return Route(*map(int, self._ask(" ".join(["R", *map(str, blocks)])).split()[1:]))

    def finished(self, replica: int) -> bool:
        """Say that one request on a replica is done."""
        return self._ask(f"D {replica}") == "K"

    def in_flight(self) -> list[int]:
        return [int(x) for x in self._ask("L").split()[2:]]


# ---- the spending gateway -------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Budget:
    cap: int
    spent: int
    reserved: int


class SpendingGateway(Service):
    """Grants a call only when its key, its team and the whole gateway all have room for its estimated cost.

    That spent plus reserved never passes the cap is proved, for every budget and any order of the threads. Amounts are
    whole numbers in a unit of your choice, such as cents. `caps[0]` is the cap of the whole gateway, and keys and teams
    are the other places in the list. Settling charges at most what was reserved, so reserve the most a call can cost.
    """
    PROGRAM = "budget_gateway"

    def __init__(self, caps: list[int], workers: int = 4, port: int = 0):
        self._start(port, workers, *caps)

    def reserve(self, key: int, team: int, amount: int) -> int | None:
        """A reservation's id, or None when one of the three budgets has no room."""
        reply = self._ask(f"R {key} {team} {amount}")
        return None if reply == "D" else int(reply[2:])

    def settle(self, reservation: int, cost: int) -> int | None:
        """Record what the call really cost, and free the rest. Returns what was charged, or None for an unknown id."""
        reply = self._ask(f"S {reservation} {cost}")
        return None if reply == "U" else int(reply[2:])

    def budget(self, number: int = 0) -> Budget:
        return Budget(*map(int, self._ask(f"Q {number}").split()[1:]))
