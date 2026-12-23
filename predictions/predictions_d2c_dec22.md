# Sealed prediction P12, a third set (written Dec 22 2026, 14:48 UTC, before any run of this comparison)

Added in the CPU-VM session (D36): the plan's test card for #12 compares the service with the reference MCP
filesystem server, current and pre-fix. The sha256 of this file is in `notes/predictions_d2c_dec22.sha256`, written
before the first run.

- **P12, #12 workspace file server** (arm T: `@modelcontextprotocol/server-filesystem` from npm, the current version
  under Node 24 and the last version before the 2025.7.1 fix). Each runs `bench/file_server/fs_bench.py check` with
  seed 2: 3,000 random operations checked against the disk, the escape set (absolute and relative paths outside the
  root, the `ws_evil` prefix of CVE-2025-53110, the directory symlink of CVE-2025-53109, and the rest), and a rename race
  of 2,000 reads while a thread swaps a directory for a symlink to the sibling and back. The pre-fix version is asked
  with its own tool name for reading (`read_file`).
  (a) The service holds every escape, and returns the secret in 0 race reads.
  (b) The pre-fix version lets at least one escape through, the CVE-2025-53110 prefix case among them.
  (c) The current version returns the secret in at least one race read (a check, then an open by path, leaves a
  window).
  How many random operations each server's answers agree with the disk is reported, not predicted: the bench holds
  this project's semantics for head, tail, listings and globs.
  First measured here.
