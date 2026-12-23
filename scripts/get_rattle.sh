#!/usr/bin/env bash
# Gets what a proof check needs into work/: Rattle's sources at the pinned commit, Bazelisk, and a Rattle compiler.
#
#   scripts/get_rattle.sh                    the prebuilt compiler from this repository's releases (about 50 MB)
#   scripts/get_rattle.sh --bootstrap        build the compiler from Rattle's sources: hours, and 32 GiB of memory
#   scripts/get_rattle.sh --compiler FILE    a compiler that you built yourself
#
# Needs x86-64 Linux with AVX2, git, curl, gcc and rustup (https://rustup.rs), 16 GiB of memory and about 10 GB of disk.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD
REPO=FareedKhan-dev/rattle-agents
COMMIT=3237c1496bb7566637d2bacf51c67d8c984d4e56
TAG=toolchain-3237c14
ASSET=rattle-3237c14-x86_64-linux.gz
COMPILER_SHA=f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0
step() { echo "== $*"; }
die() { echo "get_rattle.sh: $*" >&2; exit 1; }

mode=release
file=""
case "${1:-}" in
  "") ;;
  --bootstrap) mode=bootstrap ;;
  --compiler) mode=file; file=$(realpath "${2:?--compiler needs a file}") ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac

[ "$(uname -sm)" = "Linux x86_64" ] || die "Rattle runs on x86-64 Linux only"
grep -qw avx2 /proc/cpuinfo || die "this processor has no AVX2, which Rattle needs"
for tool in git curl gcc rustup sha256sum; do
  command -v "$tool" > /dev/null || die "$tool is missing"
done

mkdir -p work/bin work/downloads
if [ ! -x work/bin/bazel ]; then
  step "Bazelisk (it fetches Bazel $(cat .bazelversion))"
  curl -fsSL -o work/bin/bazel https://github.com/bazelbuild/bazelisk/releases/latest/download/bazelisk-linux-amd64
  chmod +x work/bin/bazel
fi

step "Rattle's sources at ${COMMIT:0:7}"
if [ ! -d work/rattle-src/.git ]; then
  git init --quiet work/rattle-src
  git -C work/rattle-src remote add origin https://github.com/anthropics/rattle.git
fi
if [ "$(git -C work/rattle-src rev-parse --verify --quiet HEAD || true)" != "$COMMIT" ]; then
  git -C work/rattle-src fetch --quiet --depth 1 origin "$COMMIT"
  git -C work/rattle-src checkout --quiet --detach "$COMMIT"
fi
(cd work/rattle-src/antt && rustup target add x86_64-unknown-linux-musl)

R=work/rattle-src/rattle
mkdir -p "$R/build"
case $mode in
  release)
    if ! echo "$COMPILER_SHA  $R/build/rattle" | sha256sum --check --status 2> /dev/null; then
      step "the prebuilt compiler ($TAG)"
      if [ -n "${GH_TOKEN:-}" ] && command -v gh > /dev/null; then
        gh release download "$TAG" --repo "$REPO" --pattern "$ASSET" --dir work/downloads --clobber
      else
        curl -fsSL -o "work/downloads/$ASSET" "https://github.com/$REPO/releases/download/$TAG/$ASSET"
      fi
      gunzip -c "work/downloads/$ASSET" > "$R/build/rattle.new"
      echo "$COMPILER_SHA  $R/build/rattle.new" | sha256sum --check --status || die "the compiler has another sha256"
      chmod +x "$R/build/rattle.new"
      mv "$R/build/rattle.new" "$R/build/rattle"
    fi ;;
  file)
    step "your compiler, $file"
    install -m 755 "$file" "$R/build/rattle" ;;
  bootstrap)
    step "building the compiler from source (a healthy run can be silent for an hour)"
    (cd "$R" && PATH="$ROOT/work/bin:$PATH" ./bootstrap.sh) ;;
esac
echo "compiler: $(sha256sum "$R/build/rattle" | cut -c1-64)"
echo "ready: scripts/prove.sh checks every proof, scripts/prove.sh edit_applier checks one"
