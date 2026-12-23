# Sealed predictions for the head-to-head runs (written Dec 22 2026, 12:57 UTC, before any of these runs)

Each prediction comes from the plan's test card (`notes/approved_plan_dec21.md`), narrowed to what today's two-hour
session can run. "Already seen in development" marks a value a development run showed before this file was written;
such a run is a confirmation, not a fresh test. Where a bench has a generator, these runs use seed 2 (development
used seeds 0 and 1). Each verdict will be met, not met, or not run. The sha256 of this file is in
`notes/predictions_d2_dec22.sha256`, written before the first run.

- **P1, #1 tokenizer** (arm T: Hugging Face `tokenizers` re-encoding the whole transcript every turn, in process):
  over 20 transcripts of 50 turns (seed 2), the service's append at turn 50 costs at most 5% of the re-encode at
  turn 50 (medians), and the ids after the last turn equal Hugging Face's in all 20 transcripts. First measured here.
- **P2, #2 chat renderer** (arm T: transformers' `apply_chat_template`, then the tokenizer): on 1,500 chats (seed 2,
  every second one with control-token text planted in its fields), the service's control tokens are the template's
  own in every planted chat (0 from content), and Hugging Face's path takes control tokens from content in at least
  one planted chat (its count is reported). A render takes at most 1/10 of Hugging Face's time on long chats (about
  32K tokens). The 0 from content was already seen in development (seeds 0 and 1); the timing is first measured here.
- **P11, #11 shell checker** (arm T: a prefix allowlist, a regex allowlist, shlex on the first word, shlex at
  operators): on the 54 hand-labelled bypass cases, the service allows none of the cases where the bash oracle sees a
  program off the allowlist run, while the prefix and regex allowlists let at least 10 through. A decision takes at
  most 20 µs on the recorded corpus (the whole stream's median over 5 runs, divided by its commands). Already seen in
  development: the grammar reference misses only the git alias case (which the oracle cannot see either), arm T lets
  20, 19 and 10 through, and the corpus stream took 4.2 µs a command.
- **P14, #14 extractor** (arm T: trafilatura 2.4.0): on WCXB test (511 pages), the service's median time per page is at
  most 1/5 of trafilatura's. Already seen in development: 0.47 ms against 22.8 ms. F1 is not predicted again: the
  test split was run once (D29: 0.8327 against 0.8643, 0.0316 below, so the plan's "within 0.03" was missed by 0.002).
- **P15, #15 tool guard** (arm T: Python `re` with the 14 rules as one alternation): on near-miss inputs, the service's
  time per byte at 1 MB is at most 2 times its time per byte at 100 KB, on both shapes (one long run after `eyJ`, and
  `eyJ` repeated); on 2,000 generated documents (seed 2) its MB/s is at least Python's. Python's times on the same
  inputs are reported. First measured here (development timed only Python, on one shape).
- **P7, #7 grammar masks** (arm N: XGrammar), run only if time remains: the time a mask step takes is within 2 times
  XGrammar's at batch 1.
