# Spending gateway

Part 15 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#spending-gateway) · called from Python as `SpendingGateway`

Many calls can look at a budget in the same moment, all see room, and pass the cap together. This gateway sets the money aside before a call and settles the real cost after it.

<div align="center"><img src="../../docs/images/reserve.gif" width="780" alt="Two requests of sixty against one cap of a hundred: checked first, both pass, and reserved first, one is refused"></div>

## Use it

```python
from rattle_agents import SpendingGateway

with SpendingGateway(caps=[100, 80, 100]) as gateway:     # the whole gateway, key 1, team 2
    call = gateway.reserve(key=1, team=2, amount=60)
    print("another 60:", gateway.reserve(key=1, team=2, amount=60))
    print("charged:", gateway.settle(call, cost=25))
    print(gateway.budget(1))
```

```text
another 60: None
charged: 25
Budget(cap=80, spent=25, reserved=0)
```

It charges at most what was reserved. Reserve the most that a call can cost, or the real bill can pass the cap.

## What is proved

- For every budget, at every moment and for any order of the workers, spent plus reserved is at most the cap.
- Settling charges at most what was reserved, and at most the real cost.
- No input can crash it, short of running out of memory or stack.
- The loop of every worker makes only these calls: `accept4`, `read`, `sendto` and `close`, besides asking for memory and waiting on locks. It opens no file and starts no program. The calls that open the port at the start are stated in the source, not proved.

The program is 366 lines of Rattle, and its proofs are 45 more.

## What is tested and measured

- That no budget ends over its cap while 200 agents reserve and settle at once. The gateway only keeps the count. Your code makes the call, and has to wait for the grant.
- A question takes 5.23 ms at the 99th percentile, against 35.3 for the same protocol in Python.

## The race

Against a check before the call with an add after it, and LiteLLM 1.114.2. With 200 agents at the cap for 10 rounds, ours never passed it, and checking first passed it in all 10. LiteLLM's budget for the whole proxy let 123 units through on a cap of 100, and its budget for one key held. Verdict: **ahead**. [How it was run](../../docs/races.md#spending-gateway).

## The protocol

```text
The protocol, one request per line over TCP on 127.0.0.1:
  `R key team amount` reserves `amount` on budgets `key`, `team` and 0 (the whole gateway): `G id` or `D`
  `S id cost` settles reservation `id` with its real cost: `C charged`, or `U` for an unknown id
  `Q budget` asks a budget's state: `B cap spent reserved`
Arguments: `budget_gateway PORT WORKERS CAP0 CAP1 ...`; budget i gets CAPi.
```

## Check it yourself

```bash
scripts/prove.sh budget_gateway                                      # check its proofs and build it again
python3 scripts/planted_bugs.py budget_gateway                       # plant the bugs below, one at a time
python3 scripts/system_calls.py budget_gateway                       # watch its system calls with strace
python3 scripts/reference_checks.py budget_gateway                   # random work against a reference in Python
python3 scripts/race.py setup budget_gateway budget_gateway_litellm  # fetch what its race needs
python3 scripts/race.py run budget_gateway budget_gateway_litellm    # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| Reserving without checking the cap | refused in `impl-Budget-try_reserve` |
| Settling that charges the full cost | refused in `impl-Budget-settle` |
| Settling that never releases the reservation | refused in `impl-Budget-settle` |
| An extra system call while serving: a debug write | refused in `serve` |
| An extra call while serving: reading the clock | refused in `serve` |
| Harmless: a larger reply line buffer | still proves, as it should |
