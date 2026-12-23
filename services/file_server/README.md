# File server

Part 2 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#file-server) · called from Python as `FileServer`

An agent's file tools should stay inside one folder. A server that checks a path's text and then opens it leaves a moment in which the folder can change. This one hands the whole path to the kernel, which refuses any step out of the workspace while it walks the path. It is an MCP server with the tool names of the reference server.

<div align="center"><img src="../../docs/images/fence.gif" width="780" alt="A folder swapped for a link between the check and the read: the old server leaks, the kernel refuses the swapped path"></div>

## Use it

```python
import tempfile

from rattle_agents import FileServer, Refused

with FileServer(tempfile.mkdtemp()) as files:
    files.write("notes.md", "ship on Tuesday")
    print(files.read("notes.md"))
    try:
        files.read("../../etc/passwd")
    except Refused as why:
        print(why)
```

```text
ship on Tuesday
Error: the path leaves the workspace
```

That the kernel keeps every path inside is tested, not proved. It needs Linux 5.6 or newer.

## What is proved

- No input can crash it, short of running out of memory or stack.
- Its only system calls are `read`, `write`, `openat2`, `close`, `statx`, `getdents64`, `mkdirat` and `renameat2`, besides asking for memory and waiting on locks. No socket call is among them, so it cannot send a file anywhere but to its own output.

The program is 1,357 lines of Rattle, and its proofs are 126 more.

## What is tested and measured

- Every open after the first starts from the workspace's own descriptor, with `RESOLVE_BENEATH` and `RESOLVE_NO_MAGICLINKS`.
- 3,000 random operations agree with what is on the disk, and all 26 escapes are refused.
- In a race with 2,000 reads, the kernel refused the swapped link 416 times, the folder was missing 1,085 times, and 499 reads opened the right file.

## The race

Against the reference MCP file server, before its two escapes were fixed (2025.3.28) and today (2.5.0). One path was asked for 2,000 times while its folder was being swapped for a link to the outside. The old server leaked the secret 157 times, the current one and ours never. Of 26 escape checks the old one failed 16, the other two none. Verdict: **level**. [How it was run](../../docs/races.md#file-server).

## The protocol

```text
The protocol is MCP over stdio: one JSON-RPC message per line, read as it arrives. The tools take the reference
server's names and arguments: `read_text_file` (and its old name `read_file`), `write_file`, `create_directory`,
`list_directory`, `move_file`, `get_file_info`, `search_files` and `list_allowed_directories`.
```

## Check it yourself

```bash
scripts/prove.sh file_server                     # check its proofs and build it again
python3 scripts/planted_bugs.py file_server      # plant the bugs below, one at a time
python3 scripts/system_calls.py file_server      # watch its system calls with strace
python3 scripts/reference_checks.py file_server  # random work against a reference in Python
python3 scripts/race.py setup file_server        # fetch what its race needs
python3 scripts/race.py run file_server          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: a socket opened before each file | refused in `open_below` |
| A read opened with plain openat, which does not stay beneath the root | refused in `open_below` |
| The last-name split looks at the byte after the cut, one past the end at the start | refused in `split_last` |
