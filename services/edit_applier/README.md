# Edit applier

Part 3 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#edit-applier) · called from Python as `EditApplier`

Agents change a file by quoting the old text and giving the new one. When the quote fits in two places, the edit can land in the wrong one, and the usual way of counting matches jumps past places that overlap. This program edits only when the quote fits in exactly one place. Otherwise it says that the quote was not found, or that it fits more than once.

<div align="center"><img src="../../docs/images/exact.gif" width="780" alt="The quote aa slides over abaaaba: a common count finds one match and edits, the applier sees two places and refuses"></div>

## Use it

```python
from rattle_agents import EditApplier

applier = EditApplier()
settings = "port = 80\nhost = local\n"
print(applier.apply(settings, old="port = 80", new="port = 443").text)
for old in ("timeout", " = "):
    print(applier.apply(settings, old=old, new="?").problem)
```

```text
port = 443
host = local

not found
found in more than one place
```

It returns the new text and never touches a file, so saving it is your part.

## What is proved

- With `Ok`, exactly one place of the file holds the quote, the bytes before and after it are unchanged, and the place now holds the replacement.
- With `not found`, no place holds the quote. With `more than one place`, at least two do, and nothing is edited.
- No input can crash it, short of running out of memory or stack.
- The work on every request ends, whatever the request holds.
- Its only system calls are `read`, and `write` on its own output, besides asking for memory and waiting on locks. It cannot open a file or reach the network.

The program is 235 lines of Rattle, and its proofs are 74 more.

## What is tested and measured

- Reading the request and writing the reply, around the proved `apply`.
- In 14,472 edits that coding agents made, 557 failed. In 462 the quote was not found, and in 42 it fit more than once.

## The race

Against replacing the first match, and counting the matches before replacing. On 20,000 generated edits, replacing the first match made 5,931 edits that should have been refused. Counting first made 35, and ours 0. Verdict: **ahead**. [How it was run](../../docs/races.md#edit-applier).

## The protocol

```text
The protocol, on standard input and output, for one or more edits:
- a request is three lengths as 8-byte little-endian numbers (file, old, new), then those bytes;
- a reply is one status byte: `A` and an 8-byte length and the edited file, or `N` (not found),
  `M` (more than one place), or `B` (a malformed request, after which nothing more is read).
```

## Check it yourself

```bash
scripts/prove.sh edit_applier                     # check its proofs and build it again
python3 scripts/planted_bugs.py edit_applier      # plant the bugs below, one at a time
python3 scripts/system_calls.py edit_applier      # watch its system calls with strace
python3 scripts/reference_checks.py edit_applier  # random work against a reference in Python
python3 scripts/race.py setup edit_applier        # fetch what its race needs
python3 scripts/race.py run edit_applier          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| A splice that copies the front again instead of the back | refused in `splice` |
| Accepting an ambiguous edit at its first match | refused in `apply` |
| A scan that stops one place early | refused in `apply` |
| An extra system call: replies written to standard error | refused in `write_all` |
| Harmless: a type written out | still proves, as it should |
