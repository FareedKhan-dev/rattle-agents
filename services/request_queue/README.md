# Fair queue

Part 13 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#fair-queue) · called from Python as `FairQueue`

One agent with a long job can keep every short one waiting. This queue counts how much of the model each program has used so far, and the one that has used the least goes first.

<div align="center"><img src="../../docs/images/fair.gif" width="780" alt="A short program in two waiting lines: behind a long job, and ahead of it because it has used less so far"></div>

## Use it

```python
from rattle_agents import FairQueue

with FairQueue(programs=2) as queue:
    for k in (1, 2, 3):
        queue.submit(0, f"long job, part {k}")
    queue.submit(1, "one short question")
    for _ in range(3):
        request = queue.take()
        print(request.program, request.payload)
        queue.done(request.id, used=100)
    print(queue.counts())
```

```text
0 long job, part 1
1 one short question
0 long job, part 2
{'waiting': 1, 'running': 0, 'done': 3, 'cancelled': 0, 'accepted': 4}
```

The model server of this race is simulated, and a program is whatever you number: an agent, a user or a team.

## What is proved

- No input can crash it, short of running out of memory or stack.
- The number of accepted requests always equals the waiting, the running, the done and the cancelled ones together, for any order of the workers.
- The loop of every worker makes only these calls: `accept4`, `read`, `sendto` and `close`, besides asking for memory and waiting on locks. It opens no file and starts no program. The calls that open the port at the start are stated in the source, not proved.

The program is 429 lines of Rattle, and its proofs are 71 more.

## What is tested and measured

- That the program that has used the least goes first, and that ties go by arrival.

## The race

Against first come first served, on a simulated model server. Half of 1,500 programs finish within 14.9 seconds instead of 17.9. Long programs pay for it, with 309.9 against 260.6 seconds on average. Verdict: **trade-off**. [How it was run](../../docs/races.md#fair-queue).

## The protocol

```text
The protocol, one request per line over TCP on 127.0.0.1:
  `S program payload`   submits a request for `program` (below PROGRAMS); the payload is the rest of the line:
                        `Q id`, or `F` when MAX_WAITING requests wait already
  `T`                   takes the next request: `R id program payload`, or `E` when none waits
  `D id used`           marks a taken request done, adding `used` to its program's service: `K`, or `U`
  `C id`                cancels a waiting request: `K`, or `U`
  `L`                   gives `L waiting running done cancelled accepted`
  anything else         gives `?`
Arguments: `request_queue PORT WORKERS PROGRAMS MAX_WAITING`.
```

## Check it yourself

```bash
scripts/prove.sh request_queue                     # check its proofs and build it again
python3 scripts/planted_bugs.py request_queue      # plant the bugs below, one at a time
python3 scripts/system_calls.py request_queue      # watch its system calls with strace
python3 scripts/reference_checks.py request_queue  # random work against a reference in Python
python3 scripts/race.py setup request_queue        # fetch what its race needs
python3 scripts/race.py run request_queue          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: every reply also written to standard error | refused in `serve` |
| The reply's digit buffer one slot short of the 20 digits a u64 can need | refused in `push_decimal` |
| The word splitter reads one byte past the end of a line with no space | refused in `cut` |
