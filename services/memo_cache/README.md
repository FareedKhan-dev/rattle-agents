# Result cache

Part 8 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#result-cache) · called from Python as `ResultCache`

Agents repeat their calls, and a cache helps only when it sees that two calls are the same. One call can be spelled in many ways: another order of its keys, other spacing, 1 or 1.0. This cache writes every call in one canonical spelling and compares that whole text.

<div align="center"><img src="../../docs/images/canon.gif" width="780" alt="Four spellings of one number run into one key, where sorted JSON stores two"></div>

## Use it

```python
from rattle_agents import ResultCache

with ResultCache() as cache:
    cache.put({"tool": "price", "args": {"id": 7, "count": 1}}, {"total": 12})
    print(cache.get_text('{"args": {"count": 1.0, "id": 7}, "tool": "price"}'))
    print(cache.get({"tool": "price", "args": {"id": 8, "count": 1}}, default="not stored"))
```

```text
{'total': 12}
not stored
```

Use it only for calls whose answer cannot change. A question takes 56.8 µs over its socket, against 15.6 in Python's own process.

## What is proved

- No input can crash it, short of running out of memory or stack.
- The counter of stored bytes never passes the cap that was set at the start, for any order of the workers.
- The loop of every worker makes only these calls: `accept4`, `read`, `sendto` and `close`, besides asking for memory and waiting on locks. It opens no file and starts no program. The calls that open the port at the start are stated in the source, not proved.

The program is 594 lines of Rattle, and its proofs are 88 more.

## What is tested and measured

- That a hit is never another call's result: the whole canonical text is compared, with numbers as exact decimals.
- That the counter of stored bytes matches what is stored.
- In one of our research agents, 45.2% of 2,281 calls repeated an earlier one.

## The race

Against a key of sorted JSON, in Python and in JavaScript. It found all 2,000 calls that were spelled another way, and gave 0 wrong results on 1,500 calls that only look alike. Python's key missed 500 and mixed up 500. JavaScript's found them all and mixed up 1,000. Verdict: **ahead**. [How it was run](../../docs/races.md#result-cache).

## The protocol

```text
The protocol, one request per line over TCP on 127.0.0.1:
  `G call`            (call: one JSON value) gives `H result` with the stored result, or `M` for a miss
  `P [call, result]`  stores a result: `S` stored, `X` already stored (kept as it was), `F` over the cap
  `N`                 gives `N entries bytes`
  any other line, or JSON that does not parse or has a repeated object key, gives `?`
Arguments: `memo_cache PORT WORKERS MAX_BYTES`.
```

## Check it yourself

```bash
scripts/prove.sh memo_cache                     # check its proofs and build it again
python3 scripts/planted_bugs.py memo_cache      # plant the bugs below, one at a time
python3 scripts/system_calls.py memo_cache      # watch its system calls with strace
python3 scripts/reference_checks.py memo_cache  # random work against a reference in Python
python3 scripts/race.py setup memo_cache        # fetch what its race needs
python3 scripts/race.py run memo_cache          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: every reply also written to standard error | refused in `serve` |
| The key order compares past the end of the shorter key | refused in `less` |
| The request number parser multiplies without a check, so a long number overflows | refused in `number` |
