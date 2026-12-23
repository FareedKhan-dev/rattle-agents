"""The three parts between many agents and the model servers."""
import random
import threading

import pytest

from rattle_agents import CacheRouter, FairQueue, SpendingGateway

pytestmark = pytest.mark.programs


def test_the_queue_serves_the_program_that_has_used_least():
    with FairQueue(programs=3) as queue:
        for program, used in ((0, 900), (1, 50), (2, 400)):
            queue.submit(program, "first")
            queue.done(queue.take().id, used)
        for program in (0, 1, 2):
            queue.submit(program, f"second of {program}")
        assert [queue.take().program for _ in range(3)] == [1, 2, 0]
        assert queue.take() is None


def test_the_queue_loses_no_request():
    with FairQueue(programs=8, max_waiting=1000, workers=9) as queue:
        ids, lock = [], threading.Lock()

        def submit(program):
            with FairQueue.connect(queue.port) as mine:
                for k in range(100):
                    got = mine.submit(program, f"{program} {k}")
                    with lock:
                        ids.append(got)

        threads = [threading.Thread(target=submit, args=(p,)) for p in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert sorted(ids) == list(range(800))
        assert queue.cancel(5) and not queue.cancel(5)
        taken = []
        while (request := queue.take()) is not None:
            taken.append(request.id)
            queue.done(request.id, 1)
        assert sorted(taken + [5]) == list(range(800))
        assert queue.counts() == {"waiting": 0, "running": 0, "done": 799, "cancelled": 1, "accepted": 800}


def test_the_queue_refuses_what_it_cannot_hold():
    with FairQueue(programs=1, max_waiting=2) as queue:
        assert [queue.submit(0, "x") for _ in range(3)] == [0, 1, None]
        with pytest.raises(ValueError):
            queue.submit(0, "two\nlines")


def test_the_router_follows_a_conversation_until_its_replica_is_busy():
    with CacheRouter(replicas=3, slack=2) as router:
        ids, homes = list(range(160)), []
        for turn in range(4):
            route = router.route(router.blocks(ids))
            homes.append(route.replica)
            assert route.matched == (0 if turn == 0 else 8 + 2 * turn) or route.replica != homes[0]
            ids += list(range(32))
        assert homes[:3] == [homes[0]] * 3 and homes[3] != homes[0]          # over the slack, so it moves
        assert sum(router.in_flight()) == 4 and router.finished(homes[0]) and sum(router.in_flight()) == 3


def test_blocks_cover_everything_before_them():
    a, b = list(range(64)), [99] + list(range(1, 64))
    assert CacheRouter.blocks(a)[:3] == CacheRouter.blocks(a[:50]) and len(CacheRouter.blocks(a)) == 4
    assert not set(CacheRouter.blocks(a)) & set(CacheRouter.blocks(b))


def test_the_gateway_agrees_with_a_ledger():
    rng, caps = random.Random(5), [5000, 1500, 1200, 3000, 2600]
    spent, reserved, open_ = [0] * 5, [0] * 5, {}
    with SpendingGateway(caps) as gateway:
        for _ in range(1500):
            if open_ and rng.random() < 0.5:
                number = rng.choice(list(open_))
                key, team, amount = open_.pop(number)
                cost = rng.randint(0, amount + 50)
                assert gateway.settle(number, cost) == min(cost, amount)
                for b in (0, key, team):
                    spent[b] += min(cost, amount)
                    reserved[b] -= amount
            else:
                key, team, amount = rng.choice((1, 2)), rng.choice((3, 4)), rng.randint(1, 60)
                room = all(spent[b] + reserved[b] + amount <= caps[b] for b in (0, key, team))
                number = gateway.reserve(key, team, amount)
                assert (number is not None) == room
                if room:
                    open_[number] = (key, team, amount)
                    for b in (0, key, team):
                        reserved[b] += amount
        assert [(x.spent, x.reserved) for x in map(gateway.budget, range(5))] == list(zip(spent, reserved))


def test_no_burst_passes_a_cap():
    with SpendingGateway([1000, 700, 700, 1000], workers=33) as gateway:
        over, start = [], threading.Barrier(32)

        def agent(key):
            with SpendingGateway.connect(gateway.port) as mine:
                start.wait()
                for _ in range(20):
                    number = mine.reserve(key, 3, 30)
                    state = mine.budget(0)
                    if state.spent + state.reserved > state.cap:
                        over.append(state)
                    if number is not None:
                        mine.settle(number, 25)

        threads = [threading.Thread(target=agent, args=(1 + k % 2,)) for k in range(32)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        end = gateway.budget(0)
        assert not over and end.reserved == 0 and 0 < end.spent <= 1000
