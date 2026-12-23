#!/usr/bin/env bash
# Builds LazyFS (https://github.com/dsrhaslab/lazyfs) in work/lazyfs-src and tries it once. LazyFS is a file system that
# forgets every write that was not synced when it is told that the power went out. The checkpoint store's race uses it.
# Needs sudo for its system packages: g++, cmake and FUSE.
set -euo pipefail
cd "$(dirname "$0")/.."
COMMIT=3edad01aa936b81fed9bd64e47e725fc5ef6c977
SRC=work/lazyfs-src
mkdir -p work

sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q g++ cmake libfuse3-dev libfuse3-3 fuse3 > work/lazyfs_apt.log
grep -q '^user_allow_other' /etc/fuse.conf || echo user_allow_other | sudo tee -a /etc/fuse.conf > /dev/null

if [ ! -d "$SRC/.git" ]; then
  git init --quiet "$SRC"
  git -C "$SRC" remote add origin https://github.com/dsrhaslab/lazyfs
fi
git -C "$SRC" fetch --quiet --depth 1 origin "$COMMIT"
git -C "$SRC" checkout --quiet --detach "$COMMIT"
(cd "$SRC/libs/libpcache" && ./build.sh) > work/lazyfs_build.log 2>&1
(cd "$SRC/lazyfs" && ./build.sh) >> work/lazyfs_build.log 2>&1

# One power cut: what was synced has to stay, and what was not has to go
try=$(mktemp -d)
sed "s|^fifo_path *=.*|fifo_path=\"$try/faults\"|" "$SRC/lazyfs/config/default.toml" > "$try/config.toml"
mkdir "$try/mnt" "$try/root"
(cd "$SRC/lazyfs" && ./scripts/mount-lazyfs.sh -c "$try/config.toml" -m "$try/mnt" -r "$try/root" -s) > "$try/log" 2>&1
trap 'fusermount3 -u "$try/mnt" || true' EXIT
for _ in $(seq 1 30); do [ -p "$try/faults" ] && mountpoint -q "$try/mnt" && break; sleep 0.5; done
python3 - "$try" <<'PY'
import os, sys, time
base = sys.argv[1]
for name, synced in (("synced", True), ("not_synced", False)):
    fd = os.open(f"{base}/mnt/{name}", os.O_WRONLY | os.O_CREAT)
    os.write(fd, b"data")
    if synced:
        os.fsync(fd)
    os.close(fd)
with open(f"{base}/faults", "w") as f:
    f.write("lazyfs::clear-cache\n")
time.sleep(1)
left = {name: os.path.getsize(f"{base}/mnt/{name}") for name in ("synced", "not_synced")}
if left != {"synced": 4, "not_synced": 0}:
    sys.exit(f"LazyFS does not lose what it should: {left}")
PY
echo "LazyFS is ready in $SRC"
