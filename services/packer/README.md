# Context packer

Part 10 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#context-packer) · called from Python as `ContextPacker`

A model server can reuse the start of a prompt that it has read before, as long as that start stays the same. Dropping the oldest message on every turn changes it every time. This packer shortens old tool outputs in place, and far enough that many turns pass before the start has to change again.

<div align="center"><img src="../../docs/images/cutoff.gif" width="780" alt="Two prompts growing under one budget: trimming the oldest message changes the start on every turn, the packer rarely"></div>

## Use it

```python
from rattle_agents import ContextPacker

packer = ContextPacker(budget=2000, low=1200)
history = [{"role": "user", "content": "Fix the failing test."}]
for turn in range(1, 7):
    history += [{"role": "assistant", "content": f"step {turn}"},
                {"role": "tool", "name": "run", "content": f"log {turn} " + "x" * 400}]
    packed = packer.pack(history)
    print(turn, len(packed.text), "bytes,", "a new start" if packed.moved else "the same start")
```

```text
1 539 bytes, the same start
2 1027 bytes, the same start
3 1515 bytes, the same start
4 878 bytes, a new start
5 1366 bytes, the same start
6 1854 bytes, the same start
```

The budget counts bytes, not tokens, and the model no longer sees all of an old tool output.

## What is proved

- No input can crash it, short of running out of memory or stack.
- The work on every request ends, whatever the request holds.
- Its only system calls are `read`, and `write` on its own output, besides asking for memory and waiting on locks. It cannot open a file or reach the network.

The program is 688 lines of Rattle, and its proofs are 143 more.

## What is tested and measured

- That the packed text fits the budget whenever shortening tool outputs can make it fit.
- That the text before the cutoff stays the same while the cutoff stays.
- That no message is dropped, and that only tool outputs are shortened.

## The race

Against LangChain's `trim_messages`, and its `ClearToolUsesEdit`. Once a chat is over its budget, 84% of each prompt can be reused, against 63% and 51%. It kept all 2,125 messages of users and assistants, trimming kept 456. Verdict: **ahead**. [How it was run](../../docs/races.md#context-packer).

## The protocol

```text
The protocol: each request is an 8-byte little-endian length and a JSON object
  {"budget": B, "low": L, "cap": C, "cutoff": c, "messages": [...]}
(B and L in bytes of packed text, L at most B; C in bytes of one tool output; c the cutoff of the last reply, 0
at the start). Each reply is `P`, then the new cutoff, 1 when the packed text is over the budget even with every
tool output before the cutoff elided (else 0), and the packed text's length, each an 8-byte little-endian number,
then the packed messages as one JSON array; or `E` and one reason byte (1: not JSON, 2: not a request of this
shape, 3: a message that cannot be written canonically); or `B` for a malformed tail, after which nothing more
is read.
```

## Check it yourself

```bash
scripts/prove.sh packer                     # check its proofs and build it again
python3 scripts/planted_bugs.py packer      # plant the bugs below, one at a time
python3 scripts/system_calls.py packer      # watch its system calls with strace
python3 scripts/reference_checks.py packer  # random work against a reference in Python
python3 scripts/race.py setup packer        # fetch what its race needs
python3 scripts/race.py run packer          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: replies written to standard error | refused in `write_all` |
| A tail cut that can read one byte past the end of the content | refused in `kept_content` |
| JSON inside a string written at the same depth, so nesting has no bound | refused in `canonical_inner` |
| A cutoff loop that never moves the cutoff | refused in `pack` |
