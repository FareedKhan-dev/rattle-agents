"""The pages and the records: links lead somewhere, examples print what is shown, and recorded files are the recorded ones."""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from rattle_agents import _run

ROOT = Path(__file__).resolve().parents[1]
PAGES = [ROOT / "README.md", *sorted(ROOT.glob("docs/*.md")), *sorted(ROOT.glob("services/*/README.md")),
         *(ROOT / f / "README.md" for f in ("bench", "predictions", "results"))]
EXAMPLE = re.compile(r"```python\n(.*?)```\n\n```text\n(.*?)```", re.S)


def name_of(page: Path) -> str:
    return page.relative_to(ROOT).as_posix()


def table(path: str) -> list[list[str]]:
    return [line.split("\t") for line in (ROOT / path).read_text(encoding="utf-8").splitlines()[1:]]


@pytest.mark.parametrize("page", PAGES, ids=name_of)
def test_links_and_images_are_there(page):
    text = re.sub(r"(?ms)^```.*?^```", "", page.read_text(encoding="utf-8"))
    for target in re.findall(r"\]\(([^)\s#]+)", text) + re.findall(r'<img src="([^"]+)"', text):
        assert target.startswith("http") or (page.parent / target).exists(), target


@pytest.mark.programs
@pytest.mark.parametrize("page", [p for p in PAGES if EXAMPLE.search(p.read_text(encoding="utf-8"))], ids=name_of)
def test_an_example_prints_what_the_page_shows(page, tmp_path):
    for code, shown in EXAMPLE.findall(page.read_text(encoding="utf-8")):
        (tmp_path / "example.py").write_text(f"import sys\nsys.path.insert(0, {str(ROOT)!r})\n{code}", encoding="utf-8")
        done = subprocess.run([sys.executable, "example.py"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
        assert (done.returncode, done.stdout) == (0, shown), done.stderr[-1000:]


@pytest.mark.programs
@pytest.mark.parametrize("command", [("-m", "rattle_agents", "demo"), ("examples/one_turn.py",)], ids=("demo", "one turn"))
def test_the_readme_shows_what_these_commands_print(command):
    done = subprocess.run([sys.executable, *command], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert done.stdout and f"```text\n{done.stdout}```" in (ROOT / "README.md").read_text(encoding="utf-8"), done.stderr[-1000:]


def test_the_programs_are_the_ones_built_with_their_proofs():
    built = {program: (code, digest) for program, _, code, digest in table("results/builds/builds.tsv")}
    assert built == {p: ("0", hashlib.sha256((_run.HERE / "bin" / p).read_bytes()).hexdigest()) for p in _run.PROGRAMS}


def test_every_planted_bug_was_refused():
    rows, totals = table("results/builds/planted_bugs.tsv"), json.loads((ROOT / "results/numbers.json").read_text("utf-8"))["totals"]
    assert sum(r[4].startswith("refused") and r[3] != "0" for r in rows) == totals["planted_bugs"]
    assert sum(r[3] == "0" for r in rows) == totals["harmless_edits"]


def test_the_predictions_are_the_sealed_files():
    seals = [line.split() for line in (ROOT / "predictions" / "SHA256SUMS").read_text().splitlines()]
    assert seals and all(hashlib.sha256((ROOT / "predictions" / f).read_bytes()).hexdigest() == d for d, f in seals)
