# Message bus

Part 18 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#message-bus) · called from Python as `MessageBus`

Agents that work together have to hear each other, also when one of them is slow. This bus keeps every channel as a numbered list, and a reader asks for whatever comes after its last number.

<div align="center"><img src="../../docs/images/cursors.gif" width="780" alt="Notes waiting for a paused reader: pub/sub drops them, the bus keeps the numbered list"></div>

## Use it

```python
from rattle_agents import MessageBus

with MessageBus(channels=2) as bus, MessageBus.connect(bus.port) as reader:
    for step in ("plan", "code", "tests"):
        bus.publish(0, f"{step} done")
    for message in reader.read(0, start=1):
        print(message.number, message.text)
```

```text
1 code done
2 tests done
```

It keeps nothing on disk, and a full bus refuses new messages.

## What is proved

- No input can crash it, short of running out of memory or stack.
- A channel's count always equals the length of its log, for any order of the workers.
- The counter of stored bytes never passes the cap that was set at the start.
- The loop of every worker makes only these calls: `accept4`, `read`, `sendto` and `close`, besides asking for memory and waiting on locks. It opens no file and starts no program. The calls that open the port at the start are stated in the source, not proved.

The program is 405 lines of Rattle, and its proofs are 54 more.

## What is tested and measured

- That a read from a number gives the messages with that number and after it, in order.
- That the counter matches what is stored, and that a message over the cap is refused, never dropped in silence.
- It takes 118,299 messages a second, against 75,396 for Redis under the same load.

## The race

Against Redis 7.0.15 pub/sub, with its default limits. 200,000 messages were sent while the reader paused for 5 seconds. Pub/sub delivered 2,761 and dropped the rest, as it is meant to, and the bus lost 0. Redis also has Streams, which keep messages and were not in this race. Verdict: **ahead**. [How it was run](../../docs/races.md#message-bus).

## The protocol

```text
The protocol, one request per line over TCP on 127.0.0.1:
  `P channel message`    publishes the rest of the line: `S seq`, or `F` over the cap
  `R channel from max`   reads up to `max` messages (at most 4096) from `from`: `M first count`, then one line
                         per message
  `N channel`            gives `N count bytes`, the channel's message count and the bus's stored bytes
  anything else          gives `?`
Arguments: `message_bus PORT WORKERS CHANNELS MAX_BYTES`.
```

## Check it yourself

```bash
scripts/prove.sh message_bus                     # check its proofs and build it again
python3 scripts/planted_bugs.py message_bus      # plant the bugs below, one at a time
python3 scripts/system_calls.py message_bus      # watch its system calls with strace
python3 scripts/reference_checks.py message_bus  # random work against a reference in Python
python3 scripts/race.py setup message_bus        # fetch what its race needs
python3 scripts/race.py run message_bus          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: every reply also written to standard error | refused in `serve` |
| The reply's digit buffer one slot short of the 20 digits a u64 can need | refused in `push_decimal` |
| The word splitter reads one byte past the end of a line with no space | refused in `cut` |
