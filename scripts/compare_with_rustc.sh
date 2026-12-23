#!/usr/bin/env bash
# The same source through two compilers: Rattle's own, and rustc. The converter turns a service into Rust and keeps every
# line of its algorithm. rustc builds it three ways: for any x86-64 machine, for x86-64-v3, which has the AVX2 that
# Rattle's programs use, and for x86-64-v3 with link-time optimization.
#
#   scripts/race.py setup tokenizer html_extractor     once, for the Python packages and the data
#   scripts/compare_with_rustc.sh                      all seven programs, or the ones named
#
# Needs rustup. Results go to work/races/rustc/, like results/rustc/. The recorded comparison of the shell checker used
# command lines from recorded agent runs, which are not published. Here it reads mutated lines of our own cases.
set -euo pipefail
cd "$(dirname "$0")/.."
PY="$PWD/work/venv/bin/python -X utf8"
[ -x work/venv/bin/python ] || { echo "run scripts/race.py setup tokenizer html_extractor first" >&2; exit 2; }
export RUSTUP_TOOLCHAIN=nightly-2026-08-15 HF_HUB_OFFLINE=1 TOKENIZERS_PARALLELISM=false WCXB="$PWD/work/wcxb"
rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --no-self-update > /dev/null 2>&1
W=work/rustc OUT=work/races/rustc TOKENIZER=work/tokenizer
IN=/dev/shm/rattle-agents-rustc                  # requests and answers stay in memory, so no disk is timed
mkdir -p "$W"/{plain,v3,v3_lto} "$OUT" "$IN"
trap 'rm -rf /dev/shm/rattle-agents-rustc' EXIT
rustc --version --verbose > "$OUT/rustc_version.txt"
BASE=(-C opt-level=3 -C codegen-units=1 -C panic=abort --edition 2021 -A warnings)
declare -A CRATES=([tokenizer]="bpe" [chat_renderer]="bpe json" [stream_calls]="json")

stream() {  # NAME: the requests that every build answers, all generated but the web pages
  case $1 in
    tokenizer) $PY bench/tokenizer/tok_bench.py stream "$TOKENIZER/tokenizer.json" "$2" --seed 3 ;;
    chat_renderer) $PY bench/chat_renderer/render_bench.py stream "$TOKENIZER" "$2" --seed 3 ;;
    stream_calls) $PY bench/stream_calls/stream_bench.py gen "$2" "$2.expected" --n 60000 --seed 3 ;;
    edit_applier) $PY bench/edit_applier/edits_bench.py gen "$2" "$2.expected" --n 20000 --seed 3 ;;
    tool_guard) $PY bench/tool_guard/guard_bench.py gen "$2" "$2.expected" --n 10000 --seed 3 ;;
    shell_checker)
      $PY bench/shell_checker/mutate.py mutants oracle/bash_stub/bypass_cases.jsonl "$W/mutants.jsonl" --n 50000 --seed 3
      $PY bench/shell_checker/dump_stream.py "$2" "$W/mutants.jsonl" ;;
    html_extractor)
      $PY - "$2" <<'PAGES'
import struct, sys
sys.path.insert(0, "bench/html_extractor")
from extract_bench import pages
with open(sys.argv[1], "wb") as f:
    for _, page in pages("test"):
        f.write(struct.pack("<Q", len(page)) + page)
PAGES
      ;;
  esac
}

for s in ${@:-tokenizer chat_renderer stream_calls edit_applier tool_guard shell_checker html_extractor}; do
  crates=()
  for c in ${CRATES[$s]:-}; do crates+=(--crate "$c=crates/$c/src/lib.rt"); done
  $PY scripts/rattle_to_rust.py "services/$s/src/main.rt" "$W/$s.rs" "${crates[@]}" > /dev/null
  # A folder for each build, because rustc names its temporary files after the program
  rustc "${BASE[@]}" -o "$W/plain/$s" "$W/$s.rs" & plain=$!
  rustc "${BASE[@]}" -C target-cpu=x86-64-v3 -o "$W/v3/$s" "$W/$s.rs" & v3=$!
  rustc "${BASE[@]}" -C target-cpu=x86-64-v3 -C lto=fat -o "$W/v3_lto/$s" "$W/$s.rs" & v3_lto=$!
  wait "$plain"
  wait "$v3"
  wait "$v3_lto"
  stream "$s" "$IN/$s.in" > "$W/$s.stream.log"
  table=()
  case $s in tokenizer | chat_renderer) table=(--tables rattle_agents/tables/qwen35.bin) ;; esac
  $PY bench/compare_with_rustc.py "$s" "$IN/$s.in" --out "$OUT/$s.json" --core 1 "${table[@]}" \
    "rattle=rattle_agents/bin/$s" "rustc=$W/plain/$s" "rustc_v3=$W/v3/$s" "rustc_v3_lto=$W/v3_lto/$s"
  rm -f "$IN/$s".*
done
