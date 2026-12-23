"""The real system calls of every program, against the list that its proof allows."""
import importlib.util
import shutil
from pathlib import Path

import pytest

from rattle_agents import _run

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "system_calls.py"
pytestmark = [pytest.mark.programs, pytest.mark.skipif(not shutil.which("strace"), reason="strace is not installed")]


@pytest.fixture(scope="module")
def watch():
    spec = importlib.util.spec_from_file_location("system_calls", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("name", _run.PROGRAMS)
def test_only_the_calls_on_the_list(watch, name):
    own, _, wrong = watch.calls(name)
    assert own and not wrong


def test_the_store_works_in_the_proved_order(watch):
    path = watch.trace("checkpoint_store")[0]
    order = [m.group(2) for line in path.read_text().splitlines() if (m := watch.NAME.match(line))
             and m.group(2) in watch.ALLOWED["checkpoint_store"] - {"read", "write"}]
    assert order == ["openat", "fsync", "close", "renameat2", "openat", "fsync", "close"]
