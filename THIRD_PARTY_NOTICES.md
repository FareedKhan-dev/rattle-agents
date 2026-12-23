# Third-party notices

The code of this repository is under the [MIT license](LICENSE), with the exceptions below.

## Rattle, by Anthropic

- **What:** [Rattle](https://github.com/anthropics/rattle) at commit `3237c1496bb7566637d2bacf51c67d8c984d4e56`, under the Apache License 2.0. Copyright 2026 Anthropic PBC.
- **In the programs:** every program in `rattle_agents/bin` is linked with Rattle's standard library.
- **Adapted source:** `services/checkpoint_store` is adapted from Rattle's `tests/programs/save` and `tests/programs/replace/durable`. The way that `services/budget_gateway`, `services/request_queue` and `services/message_bus` keep an invariant behind a lock follows Rattle's `tests/programs/keyed/channel`.
- **The compiler:** the release `toolchain-3237c14` holds a copy of Rattle's compiler, built from that commit, with its own notices beside it.
- **Texts:** the license is in [licenses/Apache-2.0.txt](licenses/Apache-2.0.txt). Rattle's notices are in [licenses/rattle/NOTICE](licenses/rattle/NOTICE) and [licenses/rattle/rattle-NOTICE](licenses/rattle/rattle-NOTICE), and the licenses of the work that its library adapts are in [licenses/rattle/library-licenses.txt](licenses/rattle/library-licenses.txt).

Rattle is a research preview. This project is not part of it, and Anthropic has not reviewed or endorsed it.

## Qwen3.5's tokenizer, by the Qwen team

- **What:** `rattle_agents/tables/qwen35.bin` is built from the tokenizer files of [Qwen/Qwen3.5-4B](https://huggingface.co/Qwen/Qwen3.5-4B) by `crates/bpe/build_tables.py`. The chat renderer writes the format of that model's chat template.
- **License:** Apache License 2.0, in [licenses/Apache-2.0.txt](licenses/Apache-2.0.txt).

## Fetched when you ask for it, and not part of this repository

| What | For | License |
|---|---|---|
| [WCXB](https://huggingface.co/datasets/murrough-foley/web-content-extraction-benchmark), the test split | the page extractor's race | CC BY 4.0 |
| [LazyFS](https://github.com/dsrhaslab/lazyfs) | the simulated power cuts | see its repository |
| The tools that each part was raced against | the races, installed into `work/` | see each project |
