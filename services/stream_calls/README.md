# Streaming parser

Part 6 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#streaming-parser) · called from Python as `StreamParser`

A model writes its tool calls as text, and most harnesses wait for the whole answer before the first tool starts. This parser reads the text as it arrives and reports each call at its closing tag, so a tool can run while the model writes the next call.

<div align="center"><img src="../../docs/images/early.gif" width="780" alt="A model's answer arriving byte by byte: the parser hands the first call over while the second is still being written"></div>

## Use it

```python
import time

from rattle_agents import StreamParser


def model():                                     # an answer, as a model streams it
    yield "I will read it.\n<tool_call>\n<function=read>\n<parameter=path>\nREADME"
    yield ".md\n</parameter>\n</function>"
    time.sleep(0.2)
    print("the model is still writing")
    yield "\n</tool_call>"


for call in StreamParser().calls(model()):
    print(call.name, call.arguments)
```

```text
read {'path': 'README.md'}
the model is still writing
```

It reads the call format of Qwen3.5. Another format needs its own parser.

## What is proved

- No input can crash it, short of running out of memory or stack.
- The work on every request ends, whatever the request holds.
- Its only system calls are `read`, and `write` on its own output, besides asking for memory and waiting on locks. It cannot open a file or reach the network.

The program is 550 lines of Rattle, and its proofs are 64 more.

## What is tested and measured

- That a stream in pieces gives the same calls as the whole text: 300 generated streams, cut at random points, agree with a second parser in Python.
- That a call is reported about 0.125 ms after its last byte.

## The race

Against waiting for the end of the answer, and parsing the text so far again after every piece. In answers with two calls, the first is ready after 2.6 of 5.28 seconds. Parsing again after every piece is just as early, and on a long answer ours needs 0.27 of its processor time. Verdict: **ahead**. [How it was run](../../docs/races.md#streaming-parser).

## The protocol

```text
The protocol: the first input byte is `T` when the stream starts inside a thinking region, anything else when it
does not; the stream follows, and offsets count from its first byte. The events, numbers as 8-byte
little-endian offsets:
- `C` call_start call_end name_start name_end count, then per parameter key_start key_end value_start
  value_end and a kind byte;
- `X` call_start error_offset, for a call that breaks the rules (the byte at error_offset is then read as text);
- `E` length state when the input ends, with state 0 in text, 1 in a thinking region, 2 inside a call.
```

## Check it yourself

```bash
scripts/prove.sh stream_calls                     # check its proofs and build it again
python3 scripts/planted_bugs.py stream_calls      # plant the bugs below, one at a time
python3 scripts/system_calls.py stream_calls      # watch its system calls with strace
python3 scripts/reference_checks.py stream_calls  # random work against a reference in Python
python3 scripts/race.py setup stream_calls        # fetch what its race needs
python3 scripts/race.py run stream_calls          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: echoing the input to standard error | refused in `serve_stdin` |
| An offset written as nine bytes instead of eight | refused in `push_u64` |
| Harmless: a type written out | still proves, as it should |
