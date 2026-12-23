"""The three parts that keep what an agent knows."""
import os
import threading

import pytest

from rattle_agents import CheckpointStore, KeywordMemory, MessageBus

pytestmark = pytest.mark.programs


def test_memory_finds_a_note_as_soon_as_it_is_added():
    with KeywordMemory() as memory:
        for k in range(500):
            memory.add(f"note {k} about topic{k % 50} and nothing else")
            assert memory.search(f"topic{k % 50}", k=100)[-1].text.startswith("note ")
        best = memory.search("topic7 499", k=3)
        assert best[0].text.startswith("note 499 ") and [h.score for h in best] == sorted(
            (h.score for h in best), reverse=True)
        assert memory.search("unseen") == []


def test_memory_is_shared_by_its_connections():
    with KeywordMemory(max_memories=2) as memory, KeywordMemory.connect(memory.port) as other:
        assert (memory.add("the user prefers python"), other.add("deploy on tuesday"), memory.add("full")) == (0, 1, None)
        assert [h.id for h in other.search("python")] == [0]


def test_store_keeps_the_last_save(tmp_path):
    store = CheckpointStore(tmp_path / "run")
    assert store.load() is None
    for state in ("first", os.urandom(300_000), b""):
        store.save(state)
        assert store.load() == (state.encode() if isinstance(state, str) else state)
    assert [p.name for p in store.folder.iterdir()] == ["state"]


def test_store_says_when_a_save_fails(tmp_path):
    store = CheckpointStore(tmp_path)
    store.save("good")
    (tmp_path / "state.tmp").mkdir()              # the new file cannot be made
    with pytest.raises(OSError):
        store.save("lost")
    assert store.load() == b"good"


def test_bus_keeps_every_message_for_a_slow_reader():
    with MessageBus(channels=2, workers=6) as bus:
        def write(who):
            with MessageBus.connect(bus.port) as mine:
                numbers = [mine.publish(1, f"{who} {k}") for k in range(300)]
                assert numbers == sorted(numbers)

        threads = [threading.Thread(target=write, args=(w,)) for w in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        got, at = [], 0
        while messages := bus.read(1, at, limit=70):
            got += messages
            at = messages[-1].number + 1
        assert [m.number for m in got] == list(range(1200)) and bus.count(1) == 1200 and bus.count(0) == 0
        for who in range(4):                      # each writer's messages stay in the order it sent them
            assert [m.text for m in got if m.text.startswith(f"{who} ")] == [f"{who} {k}" for k in range(300)]


def test_bus_refuses_what_it_cannot_hold():
    with MessageBus(channels=1, max_bytes=10) as bus:
        assert (bus.publish(0, "12345678"), bus.publish(0, "12345678")) == (0, None)
        assert [m.text for m in bus.read(0)] == ["12345678"]
