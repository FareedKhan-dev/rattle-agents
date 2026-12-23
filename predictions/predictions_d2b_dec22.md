# Sealed prediction P18, a second set (written Dec 22 2026, 14:42 UTC, before any run of this comparison)

Added in the CPU-VM session (D36) because the gap list given to him named Redis among the tools agents use today. The
other sealed predictions are in `notes/predictions_d2_dec22.md` (sha256 2083f76d...). The sha256 of this file is in
`notes/predictions_d2b_dec22.sha256`, written before the first run.

- **P18, #18 message bus** (arm T: Redis pub/sub as Ubuntu 24.04 ships it, default output-buffer limits, one channel).
  Four publisher processes each publish 50,000 messages of 1,000 bytes on one channel while the one subscriber is
  connected but does not read for the first 5 seconds; then it reads as fast as it can. Both arms use the same driver
  style: one request and one reply per publish, raw sockets, no client library.
  (a) Redis delivers fewer than all 200,000 messages to that subscriber (the count is reported, with the number of
  publishes Redis answered with 0 receivers).
  (b) The bus loses none: its reader, reading from position 0 after the same pause, gets every acknowledged message
  exactly once and unchanged; a publish past the byte cap would get an explicit `F` (the cap is set above the load).
  (c) The bus acknowledges publishes at least half as fast as Redis answers PUBLISH (messages a second over the
  publish phase, all four publishers together).
  First measured here.
