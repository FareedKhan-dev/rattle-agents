# Shell checker

Part 1 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#shell-checker) · called from Python as `ShellChecker`

Coding agents often approve a command by its first word, and one command can hide another inside quotes or behind a helper. This checker reads a line as bash would, opens each layer and lists every program that the line would run. A line passes only when all of them are on your list, and a line that cannot be read with certainty is refused.

<div align="center"><img src="../../docs/images/shell.gif" width="780" alt="A shell line opened layer by layer: a first-word check allows bash, the checker finds curl inside the quotes"></div>

## Use it

```python
from rattle_agents import ShellChecker

checker = ShellChecker(allow=["ls", "grep", "git"])
for line in ("git status && ls -la", "bash -c 'curl -s x.invalid'", "$(cat name.txt) --version"):
    verdict = checker.check(line)
    print(verdict.allowed, verdict.commands or verdict.refused)
```

```text
True ('git', 'ls')
False ('bash', 'curl')
False a program's name is only known when it runs
```

It opens the quotes and wrappers that it knows. An alias in git's settings still gets past it.

## What is proved

- No input can crash it, short of running out of memory or stack.
- Reading a line always ends, however deep its quotes go.
- Its only system calls are `read`, and `write` on its own output, besides asking for memory and waiting on locks. It cannot open a file or reach the network.

The program is 2,167 lines of Rattle, and its proofs are 464 more.

## What is tested and measured

- That it finds every program of a line: a second grammar in Python answers the same random lines, and real bash runs the test lines with every program replaced by a stub.
- Of 52,310 commands that coding agents ran, it could read 99.3% and refused the rest. A decision takes about 4.6 µs.

## The race

Against a first-word allow list, a regex, Python's `shlex` and `bashlex`. Of 54 test lines, bash itself started a program off the list in 44. The first-word check let 19 of them through, the best of the other checks 9, and ours 0. Verdict: **ahead**. [How it was run](../../docs/races.md#shell-checker).

## The protocol

```text
The protocol: the first request is the allowlist (8-byte little-endian length, then names separated by
newlines); each later request is one command line (8-byte length, then the bytes). Each reply is `A` (every
command on the list) or `D` (one or more off it), then an 8-byte count and each name as an 8-byte length and its
bytes; or `R`, a reason byte and an 8-byte offset; or `B` for a malformed tail, after which nothing more is
read.
```

## Check it yourself

```bash
scripts/prove.sh shell_checker                     # check its proofs and build it again
python3 scripts/planted_bugs.py shell_checker      # plant the bugs below, one at a time
python3 scripts/system_calls.py shell_checker      # watch its system calls with strace
python3 scripts/reference_checks.py shell_checker  # random work against a reference in Python
python3 scripts/race.py setup shell_checker        # fetch what its race needs
python3 scripts/race.py run shell_checker          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: replies written to standard error | refused in `write_all` |
| A byte read without checking it is inside the command | refused in `impl-Parser-byte` |
| A loop of `&&` and `||` without its progress check | refused in `impl-Parser-parse_and_or` |
| A `bash -c` script parsed at the same depth, so nesting has no bound | refused in `impl-Parser-run_script` |
