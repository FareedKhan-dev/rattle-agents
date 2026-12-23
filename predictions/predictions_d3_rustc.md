# Prediction for the compiler comparison (written Dec 22 2026, after the eleven races, before this run)

**Why it runs at all.** The post answers "does the proved code run slower than Rust". D31 timed the same source through
Rattle's O3 and through rustc at its default target, on development inputs. Rattle's binaries turn out to use AVX2 and
BMI instructions (counted with `objdump` on this machine today), and rustc's default x86-64 target may not, so that
comparison was tilted. Only one stream had been tried with AVX2 on (D29).

**What runs.** Seven programs whose source the converter turns into Rust line for line (`scripts/rattle_to_rust.py`):
#1 tokenizer, #2 chat renderer, #8 stream parser, #11 shell checker, #13 edit applier, #14 extractor, #15 scanner.
Rattle's final builds against three rustc builds of the same code: the default target, x86-64-v3, and x86-64-v3 with
link-time optimization. One request stream each (seed 3; #11 the recorded command corpus; #14 WCXB's test pages), nine
runs a build taking turns, one core, everything in memory, outputs byte for byte equal.

**What counts.** On each stream, the time of rustc's fastest build over Rattle's time.

**Prediction P-L.** Rattle's build is at least as fast as rustc's fastest build on five or more of the seven streams, and
slower on #8. If AVX2 closes the gap (four or fewer), the post says the two compilers are close and drops "rustc took
longer".

This note does not change the sealed file `predictions_d3.md`.
