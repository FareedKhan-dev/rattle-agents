# Dispatcher

Part 7 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#dispatcher) · called from Python as `Dispatcher`

One answer can ask for several tools, and some of them need another one's result first. This program starts every call that is ready at the same time, and sends a call that waits for others only after they have answered.

<div align="center"><img src="../../docs/images/gantt.gif" width="780" alt="Five calls on three timetables: one after another, all at once with one started too early, and in the order they need"></div>

## Use it

```python
import socketserver
import threading

from rattle_agents import Dispatcher


class Tool(socketserver.StreamRequestHandler):   # a tool server: one line in, one line out
    def handle(self):
        for line in self.rfile:
            self.wfile.write(b"done with " + line)


server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Tool)
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
port = server.server_address[1]

with Dispatcher() as tools:
    for result in tools.run([{"id": "edit", "port": port, "line": "edit a.py", "after": ["read"]},
                             {"id": "read", "port": port, "line": "read a.py"}]):
        print(result)
```

```text
{'id': 'edit', 'reply': 'done with edit a.py'}
{'id': 'read', 'reply': 'done with read a.py'}
```

It works in rounds, so it stays above the shortest possible time, 25.82 seconds.

## What is proved

- No input can crash it, short of running out of memory or stack.
- The loop of every worker makes only these calls: `accept4`, `read`, `sendto` and `close`, and for the tool servers `socket`, `connect` and `setsockopt`, besides asking for memory and waiting on locks. The calls that open the port at the start are stated in the source, not proved.

The program is 576 lines of Rattle, and its proofs are 86 more.

## What is tested and measured

- That a call is sent once, and only after everything it waits for has answered.
- That a batch with an unknown name or a circle in it sends nothing.
- That it connects to nothing but 127.0.0.1, which one line of its source says.

## The race

Against one call after another, and every call at once. 100 batches took 30.38 seconds against 52.59 one by one. Starting everything at once took 17.47 and sent 236 calls before the answer they needed, ours 0. Verdict: **ahead**. [How it was run](../../docs/races.md#dispatcher).

## The protocol

```text
The protocol, one request per line over TCP on 127.0.0.1:
  `B [{"id": "a", "port": 9001, "line": "...", "after": ["b"]}, ...]`
    runs a batch of at most 64 calls (`after` is optional). The reply is one line,
    `{"results":[{"id":"a","reply":"..."}, ...]}`, in the batch's order; a call that could not run has `"error"`
    instead of `"reply"`: "connect", "send", "no reply" (closed, timed out or longer than 16 MiB), "not UTF-8"
    or "dependency failed".
  a batch that is not such JSON, or has a repeated id, an unknown dependency, a cycle or a `line` holding a
  newline, gives `?` and sends nothing; any other line gives `?`
Arguments: `dispatcher PORT WORKERS TIMEOUT_SECONDS` (0: no read timeout).
```

## Check it yourself

```bash
scripts/prove.sh dispatcher                     # check its proofs and build it again
python3 scripts/planted_bugs.py dispatcher      # plant the bugs below, one at a time
python3 scripts/system_calls.py dispatcher      # watch its system calls with strace
python3 scripts/reference_checks.py dispatcher  # random work against a reference in Python
python3 scripts/race.py setup dispatcher        # fetch what its race needs
python3 scripts/race.py run dispatcher          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: every reply also written to standard error | refused in `serve` |
| The newline check reads one byte past the end of the line | refused in `has_newline` |
| The request number parser multiplies without a check, so a long number overflows | refused in `number` |
