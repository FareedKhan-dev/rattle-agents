# Contributing

Issues and pull requests are welcome. The rules below keep the claims of this repository true.

## A change to a program

The programs in `rattle_agents/bin` are the ones that were proved and raced, and their sha256 is recorded. So a change in `services/` or `crates/` has to come with its proof:

1. Get the compiler once with `scripts/get_rattle.sh`.
2. Change the code, its promises and its proofs, then run `scripts/prove.sh NAME`. When a proof is missing, the log in `work/proofs/` shows the goal, often with numbers that break it. Rattle's own [guide](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/GUIDE.md) explains how to answer one.
3. Run `python3 scripts/planted_bugs.py NAME`. Every planted bug must still break the proof at its place. If your change moves that place, plant the bug again in `services/NAME/variants/variants.json`.
4. Run `python3 scripts/reference_checks.py NAME`, and `python3 scripts/system_calls.py NAME`.

A new program file changes its recorded sha256, and a race that was run with the old one no longer speaks for it. Say so in the pull request.

## A change to the Python client

```bash
pip install -e ".[test]"
python -m pytest
```

The client has no dependencies, and it should stay that way. The tests need x86-64 Linux with AVX2, and skip themselves elsewhere.

## A claim in a document

- Write "proved" only for a promise that is in the source, for every input. Everything else is tested or measured.
- Every number comes from a record in `results/`.
- A race that is lost stays in the table.
