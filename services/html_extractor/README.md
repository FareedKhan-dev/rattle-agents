# Page extractor

Part 4 of [Rattle Agents](../../README.md) · [source](src/main.rt) · [proofs](proofs) · [the race](../../docs/races.md#page-extractor) · called from Python as `PageExtractor`

A web page hands an agent its article together with menus, footers and lists of links, and all of it fills the context. This program reads a page once, drops what is navigation by its tag or its name, and keeps the blocks that hold real sentences.

<div align="center"><img src="../../docs/images/extractor.gif" width="780" alt="A web page cut into blocks while it is read: the menu and the footer drop out, the article stays"></div>

## Use it

```python
from rattle_agents import PageExtractor

page = """<nav><a href="/">Home</a> <a href="/docs">Docs</a></nav>
<h1>Release notes</h1>
<p>The file server now lets the kernel keep every path inside the workspace, so a link cannot lead out.</p>
<footer>Contact us</footer>"""
with PageExtractor() as pages:
    print(pages.text(page))
```

```text
Release notes
The file server now lets the kernel keep every path inside the workspace, so a link cannot lead out.
```

The lower score comes mostly from extra lines that it keeps.

## What is proved

- No input can crash it, short of running out of memory or stack.
- The work on every request ends, whatever the request holds.
- Its only system calls are `read`, and `write` on its own output, besides asking for memory and waiting on locks. It cannot open a file or reach the network.

The program is 1,004 lines of Rattle, and its proofs are 150 more.

## What is tested and measured

- Its text against the benchmark's own, and its time.
- Odd bytes, pages cut in the middle, and deep nesting.

## The race

Against trafilatura 2.4.0, on the 511 test pages of the WCXB benchmark. It is 57 times faster, 0.64 against 36.4 ms a page at the median, and it scores lower, F1 0.833 against 0.864. Verdict: **trade-off**. [How it was run](../../docs/races.md#page-extractor).

## The protocol

```text
The protocol: each request is an 8-byte little-endian length and a page's bytes. Each reply is framed by its
8-byte length: `T` and the page's main text (blocks on their own lines). A request length past the cap gets the
framed reply `B`, and the service stops.
```

## Check it yourself

```bash
scripts/prove.sh html_extractor                     # check its proofs and build it again
python3 scripts/planted_bugs.py html_extractor      # plant the bugs below, one at a time
python3 scripts/system_calls.py html_extractor      # watch its system calls with strace
python3 scripts/reference_checks.py html_extractor  # random work against a reference in Python
python3 scripts/race.py setup html_extractor        # fetch what its race needs
python3 scripts/race.py run html_extractor          # race it again
```

| Planted in the source | What Rattle said |
|---|---|
| An extra system call: replies written to standard error | refused in `write_all` |
| The page reader trusts each step to move forward, so a step that stays put would read forever | refused in `read_page` |
| The pattern match checks the start but not the room left, so it reads past the page's end | refused in `at` |
| The open-element stack accepts one element too many and writes past its 512 slots | refused in `open` |
| The attribute scan trusts the quoted value's end to lie ahead | refused in `read_tag` |
