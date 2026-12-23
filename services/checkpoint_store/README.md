# Checkpoint store

Part 17 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#checkpoint-store) · called from Python as `CheckpointStore`

A power cut in the middle of a save can leave a file that is neither the old state nor the new one. This program writes a new file, syncs it, gives it the old one's name and then syncs the folder, in that order every time.

<div align="center"><img src="../../docs/images/fsync.gif" width="780" alt="Three saves cut by a power failure: without a sync the renamed file is empty, in the safe order it is whole"></div>

## Use it

```python
import tempfile

from rattle_agents import CheckpointStore

store = CheckpointStore(tempfile.mkdtemp())
print(store.load())
store.save('{"turn": 1}')
store.save('{"turn": 2}')
print(store.load())
```

```text
(this output comes from the next run)
```

What a disk keeps is tested with a simulator, LazyFS, which cannot test the last sync.

## What is proved

- `state.tmp` takes the name `state` only after it was created, written, synced with success, and closed.
- The folder is opened only after that rename succeeded, and then only synced and closed.
- Every byte that it writes came from its input. It creates, opens and renames no other file.
- No input can crash it, short of running out of memory or stack.

The program is 63 lines of Rattle, and its proofs are 234 more.

## What is tested

- That it reports a save only after the folder was synced.
- What is on the disk after a power cut. A save takes 1.74 ms, against 11.96 for the same steps in Python, process start included.

## The race

Against a rename with no sync, a rename with one sync, and the same steps in Python. In 1,000 simulated power cuts for each way, ours always left a whole state, and a rename with no sync left 689 torn ones. The same steps in Python held as well, so this win is the order, not the language. Verdict: **ahead**. [How it was run](../../docs/races.md#checkpoint-store).

## The protocol

```text
The record comes on standard input, and the program saves it as the file `state` of the folder it was started in.
Exit code 0 means that the file and then the folder were synced. After any other exit code, `state` holds the
last record or this one.
```

## Check it yourself

```bash
scripts/prove.sh checkpoint_store                              # check its proofs and build it again
python3 scripts/planted_bugs.py checkpoint_store               # plant the bugs below, one at a time
python3 scripts/system_calls.py checkpoint_store               # watch its system calls with strace
python3 scripts/race.py run checkpoint_store                    # race it again, after `race.py setup checkpoint_store`
```

| Planted in the source | What Rattle said |
|---|---|
| Renaming the draft before its fsync and close | refused at `rename-requires` |
| Syncing the directory before the rename | refused at `open-directory-requires` |
| An extra system call: creating a second file | refused at `create-_extra-requires` |
| Creating the draft under another name | refused at `create-to-requires` |
| Renaming the draft to another name | refused at `rename-requires` |
| Opening the directory for writing | refused at `open-directory-requires` |
| Harmless: a smaller copy buffer | still proves, as it should |
