# The records

| | |
|---|---|
| [numbers.json](numbers.json) | the numbers that the documents of this repository state, computed from the records below |
| [races/](races) | what each race printed or wrote |
| [builds/builds.tsv](builds/builds.tsv) | the build of every program with its proofs, and the sha256 of the result, which is the one in `rattle_agents/bin/SHA256SUMS` |
| [builds/planted_bugs.tsv](builds/planted_bugs.tsv) | the 72 edits, and what Rattle said to each |
| [rustc/](rustc) | the same source through two compilers, every run included |
| versions_first_machine.txt, versions_second_machine.txt | the packages on the two machines that [docs/races.md](../docs/races.md) describes |

A race that you run yourself writes the same files to `work/races/`.

## Records that need a word

- **`shell_checker.json` shows 43 lines and `shell_checker_first_race.json` shows 44.** Real bash decides which lines start a program off the list. One line uses `coproc`, whose program is sometimes stopped before it starts, so bash showed it in the first race and not in the second. The documents use 44. What each checker let through is the same in both.
- **`file_server_operations_old.txt` counts 9 of 26 held, and the documents say that 16 failed.** The script counts every answer that is not an error. One of the 17 is a search that answered "No matches found", which gives nothing away, so we count it as held.
- **`file_server_operations_*.txt` also race a folder.** On the old server that race proves nothing, because an escape before it had moved the secret. `file_server_ours.json`, `file_server_current.json` and `file_server_old.json` hold the race that counts, with a fresh folder and with an outside folder of an unrelated name.
- **`grammar_masks.json` has no version for XGrammar.** The library did not report one. It is 0.2.9, as in `versions_second_machine.txt`.
- **`worked_examples.json`** holds small cases that were worked out by hand and then answered by the programs. The GIFs show these cases.
