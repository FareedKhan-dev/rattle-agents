# The sealed predictions

Before a race ran, we wrote down what we expected and the bar for it, and recorded the sha256 of that file. The files here are those files, byte for byte. They were working notes, so they use the project's own numbers for the programs, and they name folders that are not part of this repository.

```bash
cd predictions && sha256sum --check SHA256SUMS
```

| Part | Prediction | What we expected | What came out | Verdict |
|---|---|---|---|---|
| Tokenizer | P1 | at turn 50 an addition costs at most 5% of encoding the whole text again, and the ids are equal | 1.1%, and equal ids in all 20 transcripts | met |
| Chat renderer | P2 | no control token from a message, some on Hugging Face's way, and a long chat in at most a tenth of its time | 0, 740 of 750 chats, and 0.096 of the time | met |
| Context packer | P3 | at least 20 points more of a prompt can be reused than with `trim_messages` | 84% against 63% | met |
| Cache-aware router | P4 | at least 20 points above round robin and least loaded, and the busiest copy at most 1.25 times an even share | 44% against 22% and 14%, busiest 1.07 times. Sticky sessions had no prediction, and they won | met |
| Fair queue | P5 | the median time of a program at most 0.7 times first come first served | 0.83 | **missed** |
| Spending gateway | P6 | never over a cap in ten rounds, checking first over it in all ten, LiteLLM's proxy budget overspent and its key budget not, and questions no slower than in Python | 0, 10, 123 on 100 and 100 on 100, 5.2 against 35.3 ms | met |
| Grammar masks | P7, first file | a mask within 2 times XGrammar's time | 28 times | **missed** |
| Grammar masks | P7, fourth file | no token of a valid answer refused, masks equal to the reference, and the slowest of the three a mask | 0 refused, 60 of 60 equal, the slowest | met |
| Streaming parser | P8 | the same calls as the reference, the first call within 1 ms of its last byte, and at most a tenth of the processor time of parsing again | 300 of 300 equal, 0.125 ms, but 0.27 of the processor time | **missed in part** |
| Dispatcher | P9 | at most 0.6 times the time of one by one, and no call too early | 0.578, and 0 | met |
| Result cache | P10 | every respelled call found and no wrong result, where Python's and JavaScript's keys go wrong in named ways | 2,000 of 2,000, 0 wrong, and both keys went wrong in those ways | met |
| Shell checker | P11, R11 | none of the lines that bash shows let through, at least 10 by the first word, at most 20 µs a command | 0, 19, and 4.6 µs | met |
| File server | P12, R12 | ours holds every escape, the old reference server does not, and the current one leaks in the race | ours held all 26, the old one failed 16, but the current one leaked nothing | **missed in part** |
| Edit applier | P13 | equal to its contract on all edits, the first match always wrong where a quote fits twice, counting first wrong at least 500 times, and such overlaps rare in real code | equal on 20,000, 5,931 of 5,931, but only 35, and rare | **missed in part** |
| Page extractor | P14 | at most a fifth of trafilatura's time a page | 0.64 against 36.4 ms. An earlier plan had also wanted an F1 within 0.03 of theirs, and it was 0.032 below, which was known before this file was sealed | met |
| Secret scanner | P15 | time grows in step with the text, and at least as many MB a second as Python | 0.41 and 1.01 times the time a byte at ten times the length, 172.5 against 2.4 MB a second | met |
| Keyword memory | P16 | at most a hundredth of bm25s's time, at most twice FTS5's, and the brute-force ranking | 0.13 against 2,261 and 4.2 ms, and 0 rankings differ | met |
| Checkpoint store | P17 | whole after every one of 1,000 cuts, and so are the two rivals that sync, while the rename with no sync loses at least 100 | 1,000, 1,000, 1,000, and 689 torn | met |
| Message bus | P18 | Redis pub/sub loses some to a paused reader, the bus none, at no less than half of Redis's rate | 197,239, 0, and 1.57 times its rate | met |
| All programs | R6 | on a fresh machine every program builds with its proofs, every planted bug is refused, every harmless edit proves | 18 of 18, 67 of 67, 5 of 5 | met |
| Compiler | P-L | Rattle at least as fast as rustc's fastest build on five of seven programs, and slower on the streaming parser | on 6, and slower on that one | met |

Five parts missed a bar, in part or in whole: the fair queue, the grammar masks, the streaming parser, the file server and the edit applier. The README gives those results as they came out.

| File | Written |
|---|---|
| [predictions_d2_dec22.md](predictions_d2_dec22.md) | before the first races: P1, P2, P7, P11, P14 and P15 |
| [predictions_d2b_dec22.md](predictions_d2b_dec22.md) | before the race with Redis: P18 |
| [predictions_d2c_dec22.md](predictions_d2c_dec22.md) | before the race of the file servers: P12 |
| [predictions_d3.md](predictions_d3.md) | before the other eleven races: P3 to P10, P13, P16 and P17, and three repairs, R6, R11 and R12 |
| [predictions_d3_rustc.md](predictions_d3_rustc.md) | before the comparison of the two compilers: P-L |

**What a seal shows.** That the text did not change after its hash was recorded. When it was recorded rests on our word, because the hashes were not published at the time.

**Fixes after the seal.** Three set-ups were corrected after a file was sealed, each before the full run of its race. llguidance's grammar names its special token, each call to LiteLLM carries `max_tokens: 20`, and each LiteLLM run gets a database of its own.
