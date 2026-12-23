# The races and the references

Each folder holds the race of one program and a reference that was written apart from it, in Python. `scripts/race.py` and `scripts/reference_checks.py` start them with the right settings, and every script says in its first lines how to call it.

| Folder | The race | The reference |
|---|---|---|
| shell_checker | `race_shell.py`, `baselines.py` | `grammar_ref.py`, a second grammar, with `mutate.py` for the lines |
| file_server | `cve_check.py`, `fs_bench.py` | `fs_bench.py`, against the disk itself |
| edit_applier | `race_edits.py` | `edits_bench.py` |
| html_extractor | `extract_bench.py` | `extract_bench.py check`, odd pages only |
| tool_guard | `guard_bench.py` | `guard_bench.py`, against Python's `re` |
| stream_calls | `race_stream.py`, with `wait_for_end.py` and `reparse.py` | `stream_bench.py` |
| dispatcher | `race_dispatch.py` | `dispatch_bench.py` |
| memo_cache | `race_memo.py`, with `stable_key.js` | `memo_bench.py` |
| grammar_masks | `race_masks.py` | `mask_ref.py`, a second implementation, and `mask_bench.py` |
| packer | `race_packer.py` | `pack_bench.py` |
| chat_renderer | `render_bench.py time` | `render_bench.py check`, against Hugging Face |
| tokenizer | `tok_bench.py turns` | `tok_bench.py check`, against Hugging Face |
| request_queue | `race_queue.py` | `queue_bench.py` |
| kv_router | `race_router.py` | `router_bench.py` |
| budget_gateway | `race_gateway.py`, `race_litellm.py` | `burst.py`, and `race_gateway.py` |
| memory_index | `race_index.py` | `index_bench.py`, against scoring every note |
| message_bus | `race_redis.py` | `bus_bench.py` |
| json |  | `json_bench.py`, the shared JSON crate against Python's `json` |

- `compare_with_rustc.py` times several builds of the same source against each other, and `scripts/compare_with_rustc.sh` prepares them.
- `worked_examples.py` asks the programs the small cases that the GIFs show.
- The checkpoint store's race is in [oracle/lazyfs](../oracle/lazyfs), and the bash that judges the shell checker in [oracle/bash_stub](../oracle/bash_stub).
