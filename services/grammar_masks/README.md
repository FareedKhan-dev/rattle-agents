# Grammar masks

Part 9 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#grammar-masks) · called from Python as `GrammarMasks`

A model can write a call that no parser accepts, and the turn is lost. A mask tells the sampler which tokens keep the text a valid call, so a broken one cannot be written at all. This program builds each mask from the tools and the text so far, and keeps nothing between requests.

<div align="center"><img src="../../docs/images/keys.gif" width="780" alt="A keyboard of tokens: while a tool call is written, only the keys that keep it valid stay lit"></div>

## Use it

```python
from rattle_agents import GrammarMasks, Tokenizer

tools = [{"name": "get_user", "parameters": {"properties": {"id": {"type": "integer"}}, "required": ["id"]}}]
with GrammarMasks(tools) as masks, Tokenizer() as tokenizer:
    mask = masks.mask("<tool_call>\n<function=get_user>\n<parameter=id>\n")
    print(sorted(tokenizer.decode([i]) for i in mask.ids()))
    print(masks.can_continue("<tool_call>\n<function=drop_table"))
```

```text
['-', '0', '1', '2', '3', '4', '5', '6', '7', '8', '9']
False
```

Parameters are strings, integers, booleans or one of a list of words, in the format of Qwen3.5.

## What is proved

- No input can crash it, short of running out of memory or stack.
- The work on every request ends, whatever the request holds.
- Its only system calls are `read`, and `write` on its own output, besides asking for memory and waiting on locks. It cannot open a file or reach the network.

The program is 1,241 lines of Rattle, and its proofs are 154 more.

## What is tested and measured

- That a mask holds exactly the right tokens: a second implementation in Python gives the same masks.
- llguidance takes 26.8 µs at the median and 3,128 in its slowest one in a hundred, ours 407.

## The race

Against XGrammar 0.2.9 and llguidance 1.11.0. None of the three refused a token of 100 valid answers. Ours takes 96.5 µs a mask at the median, 28 times XGrammar's 3.4, and it has nothing to prepare, where XGrammar needs 615 ms for each set of tools. Verdict: **behind**. [How it was run](../../docs/races.md#grammar-masks).

## The protocol

```text
The protocol: each request is an 8-byte little-endian length and the request, one letter and its body:
- `M`: the mask width (8 bytes: how many ids the model's logits have), the schema's length (8 bytes), the schema,
  then the text the model has written so far. Reply `M` and the mask: (width + 7) / 8 bytes, bit i % 8 of byte
  i / 8 for id i (the layout of a 32-bit word mask, least significant first).
- `A`: the schema's length, the schema, and a text. Reply `A` and one byte: 1 when the text is whole calls, else 0.
The schema is lines, each ending in a line feed: `F` and a function's name; `K`, a type letter (`s`, `i`, `b` or
`e`), `1` or `0` for required, and a parameter's name (it belongs to the last `F`); `E` and a word (it belongs to
the last `K`, whose type is `e`). The names, each function's keys and each enum's words come sorted by their
bytes, with no repeats; names and keys hold no `>`. A request that cannot be answered gets `X` and one reason byte
(1: the text is not the start of a valid output, 2: not a request, 3: the schema is refused, 4: the width is past
the cap). Every reply is framed by its 8-byte length. A request length past the cap gets the framed reply `B`, and
the service stops.
```

## Check it yourself

```bash
scripts/prove.sh grammar_masks                     # check its proofs and build it again
python3 scripts/planted_bugs.py grammar_masks      # plant the bugs below, one at a time
python3 scripts/system_calls.py grammar_masks      # watch its system calls with strace
python3 scripts/reference_checks.py grammar_masks  # random work against a reference in Python
python3 scripts/race.py setup grammar_masks        # fetch what its race needs
python3 scripts/race.py run grammar_masks          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: replies written to standard error | refused in `write_all` |
| The word range scan forgets its upper end, so a byte no word holds scans forever | refused in the proof of `narrow` |
| The mask sets a bit without checking the mask's length | refused in `set_bit` |
| A token id cast to 32 bits without being reduced first | refused in `vocab` |
