# What is proved

[Rattle](https://github.com/anthropics/rattle) checks a program while it builds it. A function can carry promises, the checker needs a proof of each promise for every input, and a normal `bazel build` succeeds only when it has them all. This page says what the eighteen programs promise, what no proof here covers, what the proofs rest on, and what they cost.

To check all of it on your own machine, run `scripts/get_rattle.sh` and then `scripts/prove.sh`.

## What every program promises

1. **No input can crash it.** No index leaves its array, no number overflows, and no `panic` can be reached. A program can still stop when the machine runs out of a resource, such as memory, stack or threads.
2. **It makes only the system calls on its list.** The list is part of the promise of `main`, or for the seven servers of the loop that every worker runs. Asking for memory and waiting on locks are always allowed.

| Program | System calls it may make | Lines of code | Lines of proof | Planted bugs refused |
|---|---|---:|---:|---:|
| [Shell checker](../services/shell_checker/README.md) | `read`, `write` | 2,167 | 464 | 4 of 4 |
| [File server](../services/file_server/README.md) | `read`, `write`, `openat2`, `close`, `statx`, `getdents64`, `mkdirat`, `renameat2` | 1,357 | 126 | 3 of 3 |
| [Edit applier](../services/edit_applier/README.md) | `read`, `write` | 235 | 74 | 4 of 4 |
| [Page extractor](../services/html_extractor/README.md) | `read`, `write` | 1,004 | 150 | 5 of 5 |
| [Secret scanner](../services/tool_guard/README.md) | `read`, `write` | 377 | 82 | 4 of 4 |
| [Streaming parser](../services/stream_calls/README.md) | `read`, `write` | 550 | 64 | 2 of 2 |
| [Dispatcher](../services/dispatcher/README.md) | `accept4`, `read`, `sendto`, `close`, `socket`, `connect`, `setsockopt` | 576 | 86 | 3 of 3 |
| [Result cache](../services/memo_cache/README.md) | `accept4`, `read`, `sendto`, `close` | 594 | 88 | 3 of 3 |
| [Grammar masks](../services/grammar_masks/README.md) | `read`, `write` | 1,241 | 154 | 4 of 4 |
| [Context packer](../services/packer/README.md) | `read`, `write` | 688 | 143 | 4 of 4 |
| [Chat renderer](../services/chat_renderer/README.md) | `read`, `write` | 932 | 156 | 4 of 4 |
| [Tokenizer](../services/tokenizer/README.md) | `read`, `write` | 433 | 84 | 4 of 4 |
| [Fair queue](../services/request_queue/README.md) | `accept4`, `read`, `sendto`, `close` | 429 | 71 | 3 of 3 |
| [Cache-aware router](../services/kv_router/README.md) | `accept4`, `read`, `sendto`, `close` | 351 | 60 | 3 of 3 |
| [Spending gateway](../services/budget_gateway/README.md) | `accept4`, `read`, `sendto`, `close` | 366 | 45 | 5 of 5 |
| [Keyword memory](../services/memory_index/README.md) | `accept4`, `read`, `sendto`, `close` | 472 | 78 | 3 of 3 |
| [Checkpoint store](../services/checkpoint_store/README.md) | `openat`, `read`, `write`, `fsync`, `close`, `renameat2` | 63 | 234 | 6 of 6 |
| [Message bus](../services/message_bus/README.md) | `accept4`, `read`, `sendto`, `close` | 405 | 54 | 3 of 3 |

Together that is 12,240 lines of code and 2,213 lines of proof, about 18 for every hundred. The checkpoint store is the outlier, with 234 lines of proof for 63 of code. The JSON and tokenizer crates that several programs share are counted in none of the rows.

A list reads like this in the source. This function may do one thing to the world outside it, which is to write to descriptor 1, its own standard output:

```rust
fn write_all(mut bytes: &[u8]) -> Result<(), Errno>
    spec { λ run. limited_to (λ _ _. call_on "write" 1) this-clauses run }
```

## What some programs promise on top

### The work on every request ends

This holds for the nine programs that only read their input and write their output: the shell checker, the edit applier, the page extractor, the secret scanner, the streaming parser, the grammar masks, the context packer, the chat renderer and the tokenizer. The code between a read and a write cannot loop forever.

The seven servers and the file server make no such promise. They wait on locks, on sockets and on the disk, and any of those can wait forever.

### A rule that is never broken

A type can carry a rule, on a line that starts with `ghost`. It takes no time and no memory when the program runs, and Rattle keeps it true for every value of that type that ever exists. These values sit behind a lock, so the rule holds for any order of the threads.

| Program | The rule | In the source |
|---|---|---|
| Spending gateway | spent plus reserved is at most the cap | `within: { spent + reserved ≤ cap }` |
| Fair queue | the waiting, running, done and cancelled requests add up to all the accepted ones | `none_lost: { accepted ≡ length ids + length run_ids + done + cancelled }` |
| Message bus | a channel's count equals the length of its log | `dense: { length log ≡ count }` |
| Message bus, result cache | the counter of stored bytes never passes the cap | `within: { bytes ≤ max }` |

The gateway's `settle` also promises that it charges at most what was reserved, and at most the real cost.

### The order of the store's calls

The checkpoint store's promise is about the log of its system calls. The new file takes the old one's name only after it was created, written, synced with success, and closed. The folder is opened only after that rename succeeded, and then only synced and closed. Every byte that it writes came from its input. The claim is in [services/checkpoint_store/specs/Lib.antt](../services/checkpoint_store/specs/Lib.antt).

### A full contract

The edit applier has the one function whose answers themselves are proved to mean what they say:

```rust
pub fn apply(text: &[u8], old: &[u8], new: &[u8]) -> Result<Vec<u8>, Miss>
    ensures applied {
        (out : List ℕ) → result ≡ Ok out →
        (at : ℕ) × specs.Hit text.now old.now at × specs.OnlyHit text.now old.now at
        × (out ≡ specs.splice text.now at (length old.now) new.now)
    }
    ensures not_found { result ≡ Err types.NotFound → specs.NoHit text.now old.now }
    ensures ambiguous {
        result ≡ Err types.Ambiguous →
        (first : ℕ) × (second : ℕ) × (first < second)
        × specs.Hit text.now old.now first × specs.Hit text.now old.now second
    }
```

The words in it are defined in [services/edit_applier/specs/Lib.antt](../services/edit_applier/specs/Lib.antt):

```text
-- `old` occurs in `text` at byte `at`: it fits there, and the bytes there are `old`.
abbrev pub Hit : List ℕ → List ℕ → ℕ → Type 0
Hit text old at = (at + length old ≤ length text) × (take (length old) (drop at text) ≡ old)

-- No place in `text` holds `old`.
abbrev pub NoHit : List ℕ → List ℕ → Type 0
NoHit text old = (at : ℕ) → ¬ (Hit text old at)

-- `at` is the only place in `text` that holds `old`.
abbrev pub OnlyHit : List ℕ → List ℕ → ℕ → Type 0
OnlyHit text old at = (other : ℕ) → Hit text old other → other ≡ at

-- `text` with the `count` bytes at `at` replaced by `new`: the bytes before and after stay as they were.
abbrev pub splice : List ℕ → ℕ → ℕ → List ℕ → List ℕ
splice text at count new = take at text ++ new ++ drop (at + count) text
```

So `Ok` comes back only when exactly one place of the text holds `old`, and then the result is the text with that one place replaced. `NotFound` means that no place holds it, and `Ambiguous` that two places do.

Read `≡` as equals, `→` as "whenever this holds, so does that", `×` as and, `¬` as not, `λ` as the start of a function, and `∪` as or.

## Do the proofs notice a bug?

A promise that nothing can break is worth little, so we broke the programs on purpose. 67 bugs were planted one at a time, and Rattle refused all 67, each at the place that we named before the run. Another 5 edits changed the code without breaking a promise, and all 5 still proved.

Each program's page lists its own bugs and what Rattle said. `python3 scripts/planted_bugs.py` plants them again, and the full record is in [results/builds/planted_bugs.tsv](../results/builds/planted_bugs.tsv).

## What no proof here covers

- **Whether an answer is right,** for every function but the edit applier's `apply`. A shell line's list of programs, a token id, a ranking and a mask are tested against references that were written apart from the programs.
- **Time and memory.** Every number of milliseconds in this repository is a measurement.
- **What a disk or a network does.** A promise about files describes system calls, not what a disk holds after a power cut.
- **The start of a server.** The few calls that open the port are stated in the source. `python3 scripts/system_calls.py` shows them.
- **The Python client.** It is ordinary code with ordinary tests.

## What the proofs rest on

A proof is as good as the things that check it. Rattle's authors list them in their [threat model](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/THREAT_MODEL.md), and these are the main ones:

- **AnTT, the proof checker.** Its kernel and its elaborator are new, and no person has read the kernel line by line.
- **The compiler's front end.** The proofs are about the compiler's own form of the program, so a bug on the way there means that another program was checked. The authors know of programs that the front end gets wrong without a word.
- **The model of the machine.** Rattle's models of x86-64 and of Linux are tested, not proved to match real systems.
- **The build.** Bazel, the build rules, the linked libraries, and the compiler's own executable.

Rattle is a research preview that has had no security audit. Its authors also list [known holes](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/THREAT_MODEL_DETAILS.md#known-holes). That is why every answer in this repository is also tested from outside.

## What the proofs cost

- **Writing them:** about 18 lines for every hundred lines of code. Most are loop invariants, and sizes that show that a recursion ends.
- **Building the compiler:** 3 hours and 23 minutes on 28 processors. `scripts/get_rattle.sh` fetches the result, so this is needed only once, or never.
- **The first build:** 225 seconds on the same machine, because it also checks Rattle's own library.
- **Every build after it:** 5.2 to 10.5 seconds a program, its proofs included.

## The same source through rustc

Do the proofs make the programs slow? Seven of the services turn into Rust line for line with [scripts/rattle_to_rust.py](../scripts/rattle_to_rust.py). rustc then built each one in three ways: for any x86-64 machine, for processors with AVX2, and for those with link-time optimization. Every build read the same requests nine times on one core and gave the same bytes.

| Program | Requests | Rattle | rustc, fastest of three | Times Rattle |
|---|---:|---:|---:|---:|
| Tokenizer | 2.1 MB | 253 ms | 522 ms | 2.07 |
| Chat renderer | 4.9 MB | 411 ms | 808 ms | 1.96 |
| Streaming parser | 16.6 MB | 301 ms | 259 ms | 0.86 |
| Edit applier | 271.9 MB | 633 ms | 2329 ms | 3.68 |
| Secret scanner | 56.8 MB | 284 ms | 335 ms | 1.18 |
| Shell checker | 18.9 MB | 209 ms | 295 ms | 1.41 |
| Page extractor | 47.0 MB | 220 ms | 274 ms | 1.25 |

rustc took longer on 6 of the seven, and less on the streaming parser. The Rust builds check their array bounds while they run. Rattle's builds have no such checks, because the proofs show that none of them could fail. These are seven small programs on one machine, so they say little about Rust in general. The record is in [results/rustc](../results/rustc), and `scripts/compare_with_rustc.sh` runs it again.
