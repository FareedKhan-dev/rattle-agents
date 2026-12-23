"""Race of the message bus against Redis pub/sub, one channel (predictions/predictions_d2b_dec22.md, P18).

    python3 race_redis.py bus BINARY [--port 7700]
    python3 race_redis.py redis [--port 6390]

Both arms: 4 publisher processes, each publishing 50,000 messages of 1,000 bytes, one request and one reply per
publish over a raw socket (no client library on either side). One subscriber connects first, then does not read for
5 seconds, then reads as fast as it can. Redis runs as a child process with Ubuntu's defaults for output buffers
(no persistence); the bus runs with a byte cap above the load. Prints one JSON summary.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import socket
import subprocess
import time

PUBLISHERS, PER, SIZE, PAUSE = 4, 50_000, 1_000, 5.0
MARK = b"$7\r\nmessage\r\n"


def body(k: int, i: int) -> bytes:
    head = b"p%d-%d-" % (k, i)
    return head + b"x" * (SIZE - len(head))


def wait_port(port: int) -> None:
    for _ in range(200):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError(f"nothing listens on {port}")


# ---- the bus: `P ch body` answers `S seq` or `F`; `R ch start count` answers `M first n` and n lines


def bus_publisher(args) -> tuple[int, int, float]:
    port, k = args
    s = socket.create_connection(("127.0.0.1", port))
    f = s.makefile("rb")
    ok = refused = 0
    t0 = time.perf_counter()
    for i in range(PER):
        s.sendall(b"P 0 " + body(k, i) + b"\n")
        line = f.readline()
        if line.startswith(b"S "):
            ok += 1
        else:
            refused += 1
    secs = time.perf_counter() - t0
    s.close()
    return ok, refused, secs


def run_bus(binary: str, port: int) -> dict:
    proc = subprocess.Popen([binary, str(port), "6", "1", str(10 ** 9)])
    try:
        wait_port(port)
        reader = socket.create_connection(("127.0.0.1", port))  # connected first, reads only after the pause
        rf = reader.makefile("rb")
        t_start = time.perf_counter()
        with mp.get_context("fork").Pool(PUBLISHERS) as pool:
            res = pool.map(bus_publisher, [(port, k) for k in range(PUBLISHERS)])
        publish_wall = time.perf_counter() - t_start
        acked = sum(r[0] for r in res)
        refused = sum(r[1] for r in res)
        time.sleep(max(0.0, PAUSE - (time.perf_counter() - t_start)))
        seen, bad, pos = set(), 0, 0
        deadline = time.time() + 300
        while pos < acked and time.time() < deadline:
            reader.sendall(b"R 0 %d 1000\n" % pos)
            head = rf.readline().split()
            n = int(head[2])
            for _ in range(n):
                m = rf.readline().rstrip(b"\n")
                parts = m.split(b"-", 2)  # b"p<k>", b"<i>", padding
                k, i = int(parts[0][1:]), int(parts[1])
                if m != body(k, i) or (k, i) in seen:
                    bad += 1
                seen.add((k, i))
            pos += n
            if n == 0:
                time.sleep(0.01)
        reader.close()
        return {"arm": "bus", "published": PUBLISHERS * PER, "acked": acked, "refused_F": refused,
                "read_back_unique": len(seen), "read_back_bad_or_duplicate": bad, "lost": acked - len(seen),
                "publish_wall_s": round(publish_wall, 3), "acked_per_s": round(acked / publish_wall)}
    finally:
        proc.terminate()
        proc.wait(timeout=10)


# ---- Redis pub/sub over RESP


def resp(*parts: bytes) -> bytes:
    out = [b"*%d\r\n" % len(parts)]
    for p in parts:
        out += [b"$%d\r\n" % len(p), p, b"\r\n"]
    return b"".join(out)


def redis_publisher(args) -> tuple[int, int, float]:
    port, k = args
    s = socket.create_connection(("127.0.0.1", port))
    f = s.makefile("rb")
    delivered = nobody = 0
    t0 = time.perf_counter()
    for i in range(PER):
        s.sendall(resp(b"PUBLISH", b"ch0", body(k, i)))
        line = f.readline()  # `:N` = subscribers that got it
        if line.startswith(b":") and int(line[1:]) > 0:
            delivered += 1
        else:
            nobody += 1
    secs = time.perf_counter() - t0
    s.close()
    return delivered, nobody, secs


def run_redis(port: int) -> dict:
    proc = subprocess.Popen(["redis-server", "--port", str(port), "--save", "", "--appendonly", "no"],
                            stdout=subprocess.DEVNULL)
    try:
        wait_port(port)
        c = socket.create_connection(("127.0.0.1", port))
        c.sendall(resp(b"CONFIG", b"GET", b"client-output-buffer-limit"))
        time.sleep(0.2)
        limits = c.recv(4096).decode("ascii", "replace").replace("\r\n", " ")
        c.sendall(resp(b"INFO", b"server"))
        time.sleep(0.2)
        version = [x for x in c.recv(65536).decode("ascii", "replace").split("\r\n") if x.startswith("redis_version")]
        c.close()
        sub = socket.create_connection(("127.0.0.1", port))
        sub.sendall(resp(b"SUBSCRIBE", b"ch0"))
        time.sleep(0.3)
        first = sub.recv(4096)  # the subscribe confirmation
        t_start = time.perf_counter()
        with mp.get_context("fork").Pool(PUBLISHERS) as pool:
            res = pool.map(redis_publisher, [(port, k) for k in range(PUBLISHERS)])
        publish_wall = time.perf_counter() - t_start
        time.sleep(max(0.0, PAUSE - (time.perf_counter() - t_start)))
        # Read as fast as possible until the server closes the connection or 3 s pass with nothing new
        got, tail, closed = 0, first[-len(MARK):], False
        sub.settimeout(3.0)
        while True:
            try:
                chunk = sub.recv(1 << 20)
            except socket.timeout:
                break
            if not chunk:
                closed = True
                break
            buf = tail + chunk
            got += buf.count(MARK)
            tail = buf[-(len(MARK) - 1):]
        sub.close()
        published = PUBLISHERS * PER
        return {"arm": "redis", "version": version, "output_buffer_limits": limits, "published": published,
                "publish_replies_with_a_receiver": sum(r[0] for r in res),
                "publish_replies_with_0_receivers": sum(r[1] for r in res),
                "subscriber_received": got, "subscriber_connection_closed_by_server": closed,
                "lost": published - got, "publish_wall_s": round(publish_wall, 3),
                "publishes_per_s": round(published / publish_wall)}
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bus")
    b.add_argument("binary")
    b.add_argument("--port", type=int, default=7700)
    r = sub.add_parser("redis")
    r.add_argument("--port", type=int, default=6390)
    a = ap.parse_args()
    out = run_bus(a.binary, a.port) if a.cmd == "bus" else run_redis(a.port)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
