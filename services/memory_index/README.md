# Keyword memory

Part 16 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#keyword-memory) · called from Python as `KeywordMemory`

An agent writes a note and may need it a second later. This index files every word as the note arrives and ranks by BM25 in whole numbers, so a new note can be found at once.

<div align="center"><img src="../../docs/images/postings.gif" width="780" alt="One new note filed by two indexes: one adds its words to its lists, the other builds everything again"></div>

## Use it

```python
from rattle_agents import KeywordMemory

with KeywordMemory() as memory:
    memory.add("the staging server listens on port 8080")
    memory.add("deploys happen on Tuesday")
    memory.add("the staging database is read only")
    for hit in memory.search("which port does staging use", k=2):
        print(hit.score, hit.text)
```

```text
32096 the staging server listens on port 8080
11165 the staging database is read only
```

It matches words, not meanings, and it keeps nothing on disk.

## What is proved

- No input can crash it, short of running out of memory or stack.
- The loop of every worker makes only these calls: `accept4`, `read`, `sendto` and `close`, besides asking for memory and waiting on locks. It opens no file and starts no program. The calls that open the port at the start are stated in the source, not proved.

The program is 472 lines of Rattle, and its proofs are 78 more.

## What is tested and measured

- That its top ten are the ones that scoring every note gives.

## The race

Against SQLite's full-text search (FTS5) and bm25s 0.3.17. With 100,000 notes held, adding one and asking takes 0.13 ms, against 4.2 for SQLite and 2,261 for bm25s, which has to index the whole list again. Verdict: **ahead**. [How it was run](../../docs/races.md#keyword-memory).

## The protocol

```text
The protocol, one request per line over TCP on 127.0.0.1:
  `A text`        adds a memory: `I id` (ids count from 0), or `F` when MAX_MEMORIES are held
  `Q k text`      the k (1 to 100) best memories for the query: `T n id score id score ...`
  `N`             gives `N memories words total_length`
  anything else   gives `?`
Arguments: `memory_index PORT WORKERS MAX_MEMORIES`.
```

## Check it yourself

```bash
scripts/prove.sh memory_index                     # check its proofs and build it again
python3 scripts/planted_bugs.py memory_index      # plant the bugs below, one at a time
python3 scripts/system_calls.py memory_index      # watch its system calls with strace
python3 scripts/reference_checks.py memory_index  # random work against a reference in Python
python3 scripts/race.py setup memory_index        # fetch what its race needs
python3 scripts/race.py run memory_index          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: every reply also written to standard error | refused in `serve` |
| The reply's digit buffer one slot short of the 20 digits a u64 can need | refused in `push_decimal` |
| The word splitter reads one byte past the end of a line with no space | refused in `cut` |
