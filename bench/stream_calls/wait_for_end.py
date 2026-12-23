"""Wait for the whole answer, then parse it once: what a harness does without early dispatch."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from stream_bench import reference  # noqa: E402


def main() -> None:
    data = sys.stdin.buffer.read()
    in_think = data[:1] == b"T"
    sys.stdout.buffer.write(reference(data[1:], in_think))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
