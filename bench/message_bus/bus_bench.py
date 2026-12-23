"""The message bus: behaviour check.

    python3 bus_bench.py check BINARY [--seed N]

Started as `BINARY PORT WORKERS CHANNELS MAX_BYTES`, the service must:
1. give every acknowledged publish a sequence number, and a read from 0 must return, at each number, exactly the
   message published with it (none lost, none duplicated, none changed) while 8 publishers and 4 slow readers
   run at once on 6 channels;
2. keep each publisher's messages in the order it sent them on a channel;
3. refuse with `F` a publish that would pass the byte cap, storing nothing, and keep serving reads;
4. answer `?` to malformed lines, and `N channel` with the count and stored bytes.
Exit code 0 when every check holds.
"""
from __future__ import annotations

import argparse
import random
import socket
import subprocess
import sys
import threading
import time


class Client:
    def __init__(self, port: int):
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.file = self.sock.makefile("rb")

    def ask(self, line: bytes) -> bytes:
        self.sock.sendall(line + b"\n")
        return self.file.readline().rstrip(b"\n")

    def read(self, channel: int, start: int, count: int) -> tuple[int, list[bytes]]:
        head = self.ask(b"R %d %d %d" % (channel, start, count))
        parts = head.split(b" ")
        if len(parts) != 3 or parts[0] != b"M":
            raise RuntimeError(f"read answered {head!r}")
        first, n = int(parts[1]), int(parts[2])
        return first, [self.file.readline().rstrip(b"\n") for _ in range(n)]

    def close(self):
        self.file.close()
        self.sock.close()


def start(binary: str, port: int, workers: int, channels: int, max_bytes: int) -> subprocess.Popen:
    proc = subprocess.Popen([binary, str(port), str(workers), str(channels), str(max_bytes)])
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return proc
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise RuntimeError("the service did not start")


def check(binary: str, seed: int) -> int:
    problems: list[str] = []
    port = 7600 + seed % 300
    channels, publishers, per_publisher = 6, 8, 400
    proc = start(binary, port, 6, channels, 10 ** 12)
    acked: dict[tuple[int, int], bytes] = {}       # (channel, seq) -> message
    sent_order: dict[tuple[int, int], list[int]] = {}  # (publisher, channel) -> seqs in send order
    lock = threading.Lock()

    def publisher(k: int):
        r = random.Random(seed * 1000 + k)
        c = Client(port)
        for i in range(per_publisher):
            ch = r.randrange(channels)
            body = b"pub%d msg%d %s" % (k, i, bytes(r.choice(b"abc xyz{}\"\\") for _ in range(r.randint(0, 60))))
            answer = c.ask(b"P %d %s" % (ch, body))
            if not answer.startswith(b"S "):
                with lock:
                    problems.append(f"publisher {k}: {answer!r}")
                continue
            seq = int(answer[2:])
            with lock:
                if (ch, seq) in acked:
                    problems.append(f"sequence {seq} on channel {ch} given twice")
                acked[(ch, seq)] = body
                sent_order.setdefault((k, ch), []).append(seq)
        c.close()

    seen_by_readers: list[dict[tuple[int, int], bytes]] = [dict() for _ in range(4)]

    def reader(k: int, stop: threading.Event):
        # Slow readers: small reads with pauses, from position 0, until publishing ends and they catch up
        c = Client(port)
        positions = [0] * channels
        r = random.Random(seed * 2000 + k)
        while True:
            done = stop.is_set()
            progressed = False
            for ch in range(channels):
                first, messages = c.read(ch, positions[ch], r.randint(1, 50))
                if first != positions[ch]:
                    problems.append(f"reader {k}: read from {positions[ch]} answered first {first}")
                for m in messages:
                    seen_by_readers[k][(ch, positions[ch])] = m
                    positions[ch] += 1
                progressed = progressed or bool(messages)
            if done and not progressed:
                break
            time.sleep(r.random() * 0.002)
        c.close()

    stop = threading.Event()
    readers = [threading.Thread(target=reader, args=(k, stop)) for k in range(4)]
    for t in readers:
        t.start()
    pubs = [threading.Thread(target=publisher, args=(k,)) for k in range(publishers)]
    for t in pubs:
        t.start()
    for t in pubs:
        t.join()
    stop.set()
    for t in readers:
        t.join()

    # 1. Every acknowledged message, at its number, for every reader; numbers dense per channel
    for ch in range(channels):
        seqs = sorted(s for (c, s) in acked if c == ch)
        if seqs != list(range(len(seqs))):
            problems.append(f"channel {ch}: sequence numbers are not 0..{len(seqs) - 1}")
    for k, seen in enumerate(seen_by_readers):
        if seen != acked:
            missing = len(set(acked) - set(seen))
            wrong = sum(1 for key in acked if key in seen and seen[key] != acked[key])
            problems.append(f"reader {k}: {missing} missing, {wrong} changed, {len(set(seen) - set(acked))} extra")
    # 2. Each publisher's order on each channel
    for (k, ch), seqs in sent_order.items():
        if seqs != sorted(seqs):
            problems.append(f"publisher {k} on channel {ch}: out of order")
    # 4. Malformed lines and counts
    c = Client(port)
    for line in [b"", b"P", b"P x hello", b"R 0 0", b"R 0 0 1 2", b"R 99 0 1", b"N 99", b"Q", b"P 99 lost"]:
        answer = c.ask(line)
        want = b"F" if line == b"P 99 lost" else b"?"
        if answer != want:
            problems.append(f"{line!r}: {answer!r}, wanted {want!r}")
    total_bytes = sum(len(m) for m in acked.values())
    for ch in range(channels):
        count = sum(1 for (cc, _) in acked if cc == ch)
        answer = c.ask(b"N %d" % ch)
        if answer != b"N %d %d" % (count, total_bytes):
            problems.append(f"N {ch}: {answer!r}, wanted count {count} bytes {total_bytes}")
    c.close()
    proc.kill()
    proc.wait()

    # 3. The cap: 100 bytes, then refusals that store nothing
    proc = start(binary, port + 1, 1, 2, 100)
    try:
        c = Client(port + 1)
        used = 0
        stored = []
        for i in range(30):
            body = b"m%02d-" % i + b"x" * 5
            answer = c.ask(b"P 1 " + body)
            fits = used + len(body) <= 100
            want_prefix = b"S " if fits else b"F"
            if not answer.startswith(want_prefix):
                problems.append(f"cap {i}: {answer!r}")
            if fits:
                used += len(body)
                stored.append(body)
        first, messages = c.read(1, 0, 100)
        if messages != stored:
            problems.append(f"cap: read back {len(messages)} messages, wanted the {len(stored)} stored")
        c.close()
    finally:
        proc.kill()
        proc.wait()

    print(f"seed {seed}: {len(acked)} acknowledged on {channels} channels, 4 slow readers each saw "
          f"{min(len(s) for s in seen_by_readers)}+; problems {len(problems)}")
    for p in problems[:20]:
        print("  ", p)
    return 0 if not problems else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["check"])
    ap.add_argument("binary")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    return check(a.binary, a.seed)


if __name__ == "__main__":
    sys.exit(main())
