#!/usr/bin/env bash
# Checks the proofs and builds the programs, then compares each program with the one that was raced.
#
#   scripts/prove.sh                      all eighteen services
#   scripts/prove.sh edit_applier ...     the ones named
#
# A `bazel build` of a service succeeds only when Rattle has checked every contract, invariant and limit on system calls
# in it. The first build also checks Rattle's own library, so it takes far longer than the rest. The logs go to
# work/proofs/, and the exit code is 0 only when every build succeeds and gives the recorded program byte for byte.
set -uo pipefail
cd "$(dirname "$0")/.."
export PATH="$PWD/work/bin:$PATH"
[ -x work/rattle-src/rattle/build/rattle ] || { echo "run scripts/get_rattle.sh first" >&2; exit 2; }
mkdir -p work/proofs
if [ $# -gt 0 ]; then
  services=("$@")
else
  mapfile -t services < <(awk '{print $2}' rattle_agents/bin/SHA256SUMS)
fi
failed=0
printf '%-18s %9s  %s\n' service seconds result
for s in "${services[@]}"; do
  [ -f "services/$s/BUILD.bazel" ] || { echo "$s: no such service" >&2; exit 2; }
  start=$(date +%s.%N)
  if bazel build "//services/$s" > "work/proofs/$s.log" 2>&1; then
    built=$(sha256sum "bazel-bin/services/$s/$s" | cut -c1-64)
    recorded=$(awk -v s="$s" '$2 == s {print $1}' rattle_agents/bin/SHA256SUMS)
    if [ "$built" = "$recorded" ]; then
      result="proved, and the same program as the recorded one"
      install -D -m 755 "bazel-bin/services/$s/$s" "work/proofs/bin/$s"
    else
      result="proved, but ANOTHER PROGRAM: ${built:0:16}, recorded ${recorded:0:16}"
      install -D -m 755 "bazel-bin/services/$s/$s" "work/proofs/other/$s"
      failed=1
    fi
  else
    result="NOT PROVED, see work/proofs/$s.log"
    failed=1
  fi
  printf '%-18s %9s  %s\n' "$s" "$(awk -v a="$start" -v b="$(date +%s.%N)" 'BEGIN {printf "%.1f", b - a}')" "$result"
done
exit "$failed"
