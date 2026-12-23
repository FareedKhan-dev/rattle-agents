"""Early dispatch written the usual way in Python.

After every piece of the stream it parses the whole text so far again with the bench's batch parser and writes the
events it has not written yet, the way streaming tool parsers in Python serving code commonly work on the text so
far. The events of a prefix are a prefix of the events of the whole stream (a fault stays a fault, and a call is
reported only once its `</function>` is in), so this writes what the service writes, at a cost that grows with the turn.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from stream_bench import reference  # noqa: E402

E_RECORD = 10  # `E`, the length, the state


def main() -> None:
    raw = sys.stdin.buffer.raw
    out = sys.stdout.buffer
    mode = b""
    while not mode:
        mode = raw.read(1)
        if mode == b"":
            out.write(reference(b"", False))
            return
    in_think = mode == b"T"
    text = bytearray()
    written = 0
    while True:
        piece = raw.read(65536)
        if not piece:
            break
        text += piece
        events = reference(bytes(text), in_think)[:-E_RECORD]
        if len(events) > written:
            out.write(events[written:])
            out.flush()
            written = len(events)
    out.write(reference(bytes(text), in_think)[written:])
    out.flush()


if __name__ == "__main__":
    main()
