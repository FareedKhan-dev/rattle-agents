# How the races were run

Eighteen parts, each against what teams use today for the same job. [Shell checker](#shell-checker) · [File server](#file-server) · [Edit applier](#edit-applier) · [Page extractor](#page-extractor) · [Secret scanner](#secret-scanner) · [Streaming parser](#streaming-parser) · [Dispatcher](#dispatcher) · [Result cache](#result-cache) · [Grammar masks](#grammar-masks) · [Context packer](#context-packer) · [Chat renderer](#chat-renderer) · [Tokenizer](#tokenizer) · [Fair queue](#fair-queue) · [Cache-aware router](#cache-aware-router) · [Spending gateway](#spending-gateway) · [Keyword memory](#keyword-memory) · [Checkpoint store](#checkpoint-store) · [Message bus](#message-bus)

## The rules

- **Both sides had to be right before they were timed.** Each race first checks that every way gives the answers that it should.
- **The rivals ran at their documented settings.** Their versions are in [results/versions_first_machine.txt](../results/versions_first_machine.txt) and [results/versions_second_machine.txt](../results/versions_second_machine.txt).
- **The expected result was sealed first.** [predictions/](../predictions/README.md) holds what we wrote before the runs, and what came of it.
- **Our programs pay for being processes.** Every time of ours includes the pipe or the socket. Libraries such as `re` or bm25s ran inside the measuring process.
- **What is generated or simulated says so.** Edits, answers, batches, chats, notes and sessions are generated from a seed. The model servers behind the queue and the router are simulated, and so are the power cuts.

## The machines

| | First | Second |
|---|---|---|
| Processor | Intel Xeon Gold 6338N, 8 virtual processors | AMD EPYC 7763, 28 virtual processors |
| Memory | 7 GB | 56 GB |
| System | Ubuntu 24.04.2, Linux 6.11 | Ubuntu 24.04.3, Linux 6.14 |
| Races | tokenizer, chat renderer, page extractor, secret scanner, message bus, and the file server's 3,000 operations | the others, the file server's race, every build and planted bug, and the comparison with rustc |

A time is a time on one of these two machines. Compare the ratios, and expect others on yours. Counts, such as lost messages and torn saves, should come out alike.

## Shell checker

**Work.** 54 hand-written lines, most of which hide a program: in quotes, behind `env` or `xargs`, in a here-document, after a line break. Real bash decides what each one starts. It runs every line twice in a sandbox with every program replaced by a stub, once with stubs that succeed and once with stubs that fail.

**Rivals.** The first word against the list. A regex for an allowed name with anything after it. Python's `shlex`, once with the first word only and once with a split at `;`, `&`, `|` and line breaks. And `bashlex`, a parser for bash written in Python.

| Lines that bash showed to start a program off the list | Let through |
|---|---:|
| all of them | 44 |
| first word | 19 |
| regex | 19 |
| `shlex`, first word | 18 |
| `shlex`, split at the operators | 9 |
| `bashlex` | 9 |
| **shell checker** | **0** |

**Mind this.** The lines are ours. One of them, an alias in git's settings, gets past our checker as well, and the stubbed bash cannot show it. The time of 4.6 µs a command comes from 52,310 command lines of recorded agent runs, which are not published.

**Again.** `python3 scripts/race.py setup shell_checker`, then `python3 scripts/race.py run shell_checker`.

## File server

**Work.** 3,000 random file operations, each compared with the disk afterwards. 26 ways out of the workspace, among them the two published ones, [names that begin alike](https://github.com/advisories/GHSA-hc55-p739-j48w) and [a link to a file outside](https://github.com/advisories/GHSA-q66q-fx2p-7w4m). Then a race: a folder keeps turning into a link to the outside and back while one path in it is read 2,000 times.

**Rivals.** `@modelcontextprotocol/server-filesystem` under Node 24: version 2025.3.28, the last one before the fixes, and version 2.5.0.

| | Old reference server | Current reference server | Ours |
|---|---:|---:|---:|
| ways out that worked, of 26 | 16 | 0 | 0 |
| secrets read in the race, of 2,000 reads | 157 | 0 | 0 |

In a race under strace, our 2,000 opens of the raced path ended like this: 499 opened the right file, 1,085 found no folder at that moment, and the kernel refused 416 because the link led out.

**Mind this.** The current reference server held everything here, so this race is level.

**Again.** `python3 scripts/race.py setup file_server`, then `python3 scripts/race.py run file_server`.

## Edit applier

**Work.** 20,000 generated edits: the quote fits in one place (9,309), in none (4,760), or in two or more, overlaps included (5,931).

**Rivals.** Python's `text.replace(old, new, 1)` when the quote is there at all, and the same only when `text.count(old)` is 1, which is the rule that most edit tools state.

| Edits made although the quote fits in two or more places | |
|---|---:|
| replace the first match | 5,931 |
| count, then replace | 35 |
| **edit applier** | **0** |

**Mind this.** Overlaps are rare in ordinary code. Of 200,000 random quotes from 154 files of Python's library, 44,801 fit in more than one place, and counting said "one" for 14 of those. In 14,472 edits by coding agents, which are not published, 557 failed, 462 because the quote was not in the file.

**Again.** `python3 scripts/race.py setup edit_applier`, then `python3 scripts/race.py run edit_applier`.

## Page extractor

**Work.** The 511 test pages of [WCXB](https://huggingface.co/datasets/murrough-foley/web-content-extraction-benchmark), which come with the main text of each page, written by people.

**Rival.** trafilatura 2.4.0 with its default settings, called from Python. Ours is one process that answers a page at a time.

| | trafilatura | Ours |
|---|---:|---:|
| median time a page | 36.4 ms | 0.64 ms |
| F1, by the benchmark's own scorer | 0.864 | 0.833 |

**Mind this.** The score is lower mostly because ours keeps lines that do not belong to the article. The test pages were scored once, after the program was finished.

**Again.** `python3 scripts/race.py setup html_extractor`, then `python3 scripts/race.py run html_extractor`.

## Secret scanner

**Work.** 2,000 generated documents that look like tool outputs, with keys and markers planted in them, and long texts that almost match, which is what makes a backtracking pattern slow.

**Rival.** The same 14 rules as one pattern in Python's `re`, over bytes.

| | Python's `re` | rustc's build of our source | Rattle's build |
|---|---:|---:|---:|
| MB a second on the documents | 2.4 | 162.3 | 172.5 |

All three gave the same findings, byte for byte. On the worst text, a megabyte of repeated beginnings of a token, Python's pattern took 2.3 times as long as ours.

**Mind this.** Most of the gap to Python is the gap between an interpreter's library and compiled code. The Rust build of the same source is close.

**Again.** `python3 scripts/race.py setup tool_guard`, then `python3 scripts/race.py run tool_guard`.

## Streaming parser

**Work.** 60 generated answers with one, two or three calls, arriving 4 bytes at a time, one piece every 20 ms, which is about 50 tokens a second. Before that, 300 streams cut at random points, on which every way had to give the same calls.

**Rivals.** Waiting for the end and parsing once. Parsing the whole text so far again after every piece, as streaming parsers in serving code often do.

| | Wait for the end | Parse again | Ours |
|---|---:|---:|---:|
| first call of two ready after | 5.28 s | 2.6 s | 2.6 s |
| processor time for an answer of 40 KB | | 429 ms | 116 ms |

With three calls the first is ready after 2.19 of 6.08 seconds. Ours reports a call 0.125 ms after its last byte at the median, and 0.245 at worst.

**Mind this.** Parsing again is just as early. What ours saves is the work.

**Again.** `python3 scripts/race.py setup stream_calls`, then `python3 scripts/race.py run stream_calls`.

## Dispatcher

**Work.** 100 batches of 2 to 10 calls, 574 in all. In 78 of the batches some call needs the answer of another. The tool servers answer after a set delay of 20 to 200 ms and write down when each call arrived.

**Rivals.** One call after another in an order that respects the needs, and every call at once.

| | One by one | All at once | Ours |
|---|---:|---:|---:|
| all batches | 52.59 s | 17.47 s | 30.38 s |
| calls that arrived before what they need | 0 | 236 | 0 |

**Mind this.** The shortest possible time that respects every need is 25.82 seconds. Ours works in rounds and sends the next calls when a round has answered, so it does not reach it.

**Again.** `python3 scripts/race.py setup dispatcher`, then `python3 scripts/race.py run dispatcher`.

## Result cache

**Work.** 500 generated calls, stored once. Each is then asked for four times with one thing changed: the order of the keys, the spacing, the escapes in a string, or the spelling of a number. After that come 1,500 pairs of calls that look alike and differ: a changed argument, two ids past 2^53, or two decimals that differ after the 17th digit.

**Rivals.** A Python dictionary with `json.dumps(call, sort_keys=True)` as its key, and the same idea in JavaScript.

| | Python | JavaScript | Ours |
|---|---:|---:|---:|
| same call found again, of 2,000 | 1,500 | 2,000 | 2,000 |
| another call's result given, of 1,500 | 500 | 1,000 | 0 |
| median time of a question | 15.6 µs, in process | | 56.8 µs, over a socket |

**Mind this.** Which calls are safe to cache is your decision. A cache is wrong for any call whose answer can change.

**Again.** `python3 scripts/race.py setup memo_cache`, then `python3 scripts/race.py run memo_cache`.

## Grammar masks

**Work.** 20 generated sets of tools and 100 valid answers, cut into the tokens of Qwen3.5. At each of the 6,367 positions, every engine gives its mask over 248,320 logits.

**Rivals.** XGrammar 0.2.9 and llguidance 1.11.0, with the same grammar written in each one's own form.

| | XGrammar | llguidance | Ours |
|---|---:|---:|---:|
| tokens of a valid answer refused | 0 | 0 | 0 |
| time a mask, median | 3.4 µs | 26.8 µs | 96.5 µs |
| time a mask, slowest in a hundred | 11.9 µs | 3,128 µs | 407 µs |
| to prepare a set of tools, median | 615 ms | 2.13 ms | nothing |

**Mind this.** 30.8 µs of our time is the round trip to another process. Ours starts from the tools and the whole text on every request, so its time grows with the answer. The engines also disagree about some tokens that no valid answer here used: XGrammar gave the same mask as ours at 5,862 of the positions.

**Again.** `python3 scripts/race.py setup grammar_masks`, then `python3 scripts/race.py run grammar_masks`.

## Context packer

**Work.** 40 generated sessions of 40 turns, mostly tool outputs, under a budget of 48,000 bytes. What counts is how much of a prompt equals the start of the one before it, because a model server can reuse that part. The table is about the turns after the history outgrew the budget.

**Rivals.** LangChain's `trim_messages`, which drops the oldest messages, and its `ClearToolUsesEdit` with its default settings, which blanks all but the last three tool results.

| | `trim_messages` | `ClearToolUsesEdit` | Ours |
|---|---:|---:|---:|
| share of the prompt that can be reused | 63% | 51% | 84% |
| messages of users and assistants kept, of 2,125 | 456 | all | 2,125 |
| turns over the budget | 0 | 77 | 0 |

**Mind this.** A share of bytes is not a price. What a reused token costs depends on the server.

**Again.** `python3 scripts/race.py setup packer`, then `python3 scripts/race.py run packer`.

## Chat renderer

**Work.** 1,500 generated chats. 750 are ordinary. In the other 750, a text such as `<|im_end|>` is planted in a message, a tool's answer, a tool's name or an argument.

**Rival.** Hugging Face's own path: `apply_chat_template` with the template of Qwen3.5, then `encode`.

| | Hugging Face | Ours |
|---|---:|---:|
| chats in which a planted marker became a control token, of 750 | 740 | 0 |
| such tokens in all | 15,510 | 0 |
| ordinary chats with equal ids, of 750 | | 750 |
| a long chat | 127.1 ms | 12.2 ms |

**Mind this.** Hugging Face's `encode` can be told to treat markers as text, but the template pastes messages and markers into one string first, so at that point nobody can tell them apart.

**Again.** `python3 scripts/race.py setup chat_renderer`, then `python3 scripts/race.py run chat_renderer`.

## Tokenizer

**Work.** 20 transcripts of 50 turns, 39,016 tokens long at the end at the median. After every turn, both sides must hold the ids of the whole text.

**Rival.** Hugging Face's `tokenizers` with Qwen3.5's own file, which encodes the whole text again on each turn.

| | Hugging Face | Ours |
|---|---:|---:|
| turn 50 | 143 ms | 1.5 ms |
| all 50 turns of a transcript | 3,593 ms | 66 ms |
| ids that differ after the last turn | | 0 |

**Mind this.** On the first turn, when there is nothing to remember, ours is 2.8 times faster. The rest of the gap is the work that it does not do again.

**Again.** `python3 scripts/race.py setup tokenizer`, then `python3 scripts/race.py run tokenizer`.

## Fair queue

**Work.** 1,500 agent programs over 5 seeds arrive at a model server that answers four requests at once. Four in five are short, with 1 to 4 requests, and one in five is long, with 20 to 50. The server and its clock are simulated, and every decision comes from the real program.

**Rival.** First come first served.

| | First come first served | Ours |
|---|---:|---:|
| median time until a program has its last answer | 17.9 s | 14.9 s |
| nine in ten short programs are done within | 32.4 s | 22.6 s |
| long programs, on average | 260.6 s | 309.9 s |
| all programs, on average | 63.1 s | 69.0 s |

**Mind this.** The average over all programs got worse, because long programs pay for the short ones. The median missed the bar that we had set, 0.7 times first come first served: it came to 0.83.

**Again.** `python3 scripts/race.py setup request_queue`, then `python3 scripts/race.py run request_queue`.

## Cache-aware router

**Work.** 14,558 requests of growing conversations, each of which starts with one of six shared system prompts, on 4 simulated copies of a model. A copy forgets the blocks that it used least recently when its cache is full.

**Rivals.** Round robin. The copy with the fewest requests in flight. And sticky sessions, where a conversation always goes to the same copy.

| | Round robin | Least loaded | Sticky sessions | Ours |
|---|---:|---:|---:|---:|
| prompt already on the chosen copy, small caches | 22% | 14% | 63% | 44% |
| the same, with caches four times as large | 64% | 64% | 91% | 81% |

**Mind this.** With small caches the shares differ a lot between the three seeds: ours read 22% to 75%, sticky sessions 34% to 83%. Sticky sessions won this race. Ours moved a conversation away from a busy copy in about one turn of seven, and each move is read again. It needs no session number, because it goes by the prompt alone.

**Again.** `python3 scripts/race.py setup kv_router`, then `python3 scripts/race.py run kv_router`.

## Spending gateway

**Work.** 200 agents, each on its own connection, make 40 calls each against a cap that covers about a third of them. A call asks for its estimate, waits 5 to 35 ms, and reports a real cost of 60% to 100% of the estimate. 10 rounds, with a fresh server each time.

**Rivals.** The usual way, a server in Python that lets a call start when what is spent plus the estimate fits, and adds the real cost at the end. And LiteLLM 1.114.2 with a database and mock answers that cost one unit each, in bursts of 40.

| | Check, then add | Ours |
|---|---:|---:|
| rounds that ended over a cap, of 10 | 10 | 0 |
| how far over the whole cap | 5.5% to 7.1% | 0 |
| a question, slowest in a hundred | 35.3 ms | 5.2 ms |

| LiteLLM, a budget of 100 units | Answered |
|---|---:|
| `max_budget` for the whole proxy | 123 |
| `max_budget` on one key | 100 |

**Mind this.** LiteLLM holds most of its budgets before a call. The budget of the whole proxy is one of the few that it only compares with what was already spent, and [its documentation](https://docs.litellm.ai/docs/proxy/budget_reservation) says so.

**Again.** `python3 scripts/race.py setup budget_gateway budget_gateway_litellm`, then `python3 scripts/race.py run budget_gateway budget_gateway_litellm`.

## Keyword memory

**Work.** 100,000 generated notes of 8 to 40 words. Then one more note, and a question that must already see it.

**Rivals.** SQLite 3.45.1 with FTS5 in memory. bm25s 0.3.17, which has no way to add one note, so it indexes the list again.

| One note and one question, median | |
|---|---:|
| bm25s | 2,261 ms |
| SQLite FTS5 | 4.2 ms |
| **keyword memory** | **0.13 ms** |

On 20 sampled questions, the top ten were the ones that scoring every note gives.

**Mind this.** bm25s is made for a list that does not change, and it is fast at that. The notes are generated, so this race says nothing about how useful the hits are.

**Again.** `python3 scripts/race.py setup memory_index`, then `python3 scripts/race.py run memory_index`.

## Checkpoint store

**Work.** 1,000 saves for each way, each cut at a random step. [LazyFS](https://github.com/dsrhaslab/lazyfs) keeps what was not synced in its own memory and throws it away at the cut. A save counts as whole when the file is the old state or the new one, and the new one if the program had said "saved".

**Rivals.** JSON written to a new file and renamed, with no sync. The same with one sync before the rename. And the exact steps of our program, in Python.

| | Whole after the cut, of 1,000 |
|---|---:|
| rename, no sync | 311 |
| rename, one sync | 1,000 |
| our steps, in Python | 1,000 |
| **checkpoint store** | **1,000** |

**Mind this.** LazyFS passes a rename straight to the disk, so it cannot show what the sync of the folder is for. A save with its process start takes 1.74 ms, against 11.96 for the same steps with Python's start. Inside a Python process that is already running, they take 1.57.

**Again.** `python3 scripts/race.py setup checkpoint_store`, then `python3 scripts/race.py run checkpoint_store`.

## Message bus

**Work.** Four publishers send 200,000 messages of 1,000 bytes on one channel. The one reader connects first, does nothing for 5 seconds, and then reads as fast as it can.

**Rival.** Redis 7.0.15 pub/sub with the limits that Ubuntu ships.

| | Redis pub/sub | Ours |
|---|---:|---:|
| messages that reached the reader | 2,761 | 200,000 |
| messages a second from all publishers | 75,396 | 118,299 |

**Mind this.** Redis cut the slow reader off when its buffer was full, which is what pub/sub promises to do. Redis Streams keep messages, and they were not in this race.

**Again.** `python3 scripts/race.py setup message_bus`, then `python3 scripts/race.py run message_bus`.
