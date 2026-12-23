# Cache-aware router

Part 14 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#cache-aware-router) · called from Python as `CacheRouter`

Every copy of a model keeps the prompts that it has read. A chat that moves to another copy on each turn is read from the start each time. This router sends a request to the copy that was last given the longest start of its prompt, unless that copy is much busier than the others.

<div align="center"><img src="../../docs/images/affinity.gif" width="780" alt="One conversation sent three ways over four copies of a model: round robin, sticky sessions, and the router"></div>

## Use it

```python
from rattle_agents import CacheRouter

system, chat = list(range(64)), list(range(100, 132))     # token ids: four blocks, then two
with CacheRouter(replicas=2) as router:
    print(router.route(router.blocks(system + chat)))
    print(router.route(router.blocks([9] * 64)))
    print(router.route(router.blocks(system + chat + [7] * 16)))
```

```text
Route(replica=0, matched=0)
Route(replica=1, matched=0)
Route(replica=0, matched=6)
```

It learns from hashes alone, one for each block of sixteen tokens, and never sees a prompt.

## What is proved

- No input can crash it, short of running out of memory or stack.
- The loop of every worker makes only these calls: `accept4`, `read`, `sendto` and `close`, besides asking for memory and waiting on locks. It opens no file and starts no program. The calls that open the port at the start are stated in the source, not proved.

The program is 351 lines of Rattle, and its proofs are 60 more.

## What is tested and measured

- That it finds the longest start that a copy was given, and that the busiest copy stays close to an even share: 1.07 times.
- With caches four times as large, ours reads 81% from them, sticky sessions 91% and round robin 64%.

## The race

Against round robin, least loaded, and sticky sessions, on four simulated copies. 44% of each prompt was already on the chosen copy, against 22% with round robin. Keeping every session on one copy reached 63%, so for plain chats that is the better choice. Verdict: **behind**. [How it was run](../../docs/races.md#cache-aware-router).

## The protocol

```text
The protocol, one request per line over TCP on 127.0.0.1:
  `R h1 h2 ... hk`   routes a request whose prompt has k blocks: `A replica matched`, where `matched` is how
                     many leading blocks the chosen replica was last given
  `D replica`        one request on `replica` has finished: `K`, or `U` when it has none in flight
  `L`                gives `L entries load0 load1 ...`
  anything else      gives `?`
Arguments: `kv_router PORT WORKERS REPLICAS MAX_ENTRIES SLACK`.
```

## Check it yourself

```bash
scripts/prove.sh kv_router                     # check its proofs and build it again
python3 scripts/planted_bugs.py kv_router      # plant the bugs below, one at a time
python3 scripts/system_calls.py kv_router      # watch its system calls with strace
python3 scripts/reference_checks.py kv_router  # random work against a reference in Python
python3 scripts/race.py setup kv_router        # fetch what its race needs
python3 scripts/race.py run kv_router          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: every reply also written to standard error | refused in `serve` |
| The reply's digit buffer one slot short of the 20 digits a u64 can need | refused in `push_decimal` |
| The word splitter reads one byte past the end of a line with no space | refused in `cut` |
