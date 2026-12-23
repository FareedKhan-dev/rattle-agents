"""The five parts between an agent and what it touches."""
import random

import pytest

from rattle_agents import EditApplier, FileServer, PageExtractor, Refused, SecretScanner, ShellChecker

pytestmark = pytest.mark.programs
ALLOW = ["ls", "grep", "git", "timeout", "bash", "xargs", "find"]


@pytest.mark.parametrize("line, allowed, commands", [
    ("ls -la src", True, ("ls",)),
    ("ls; rm -rf build", False, ("ls", "rm")),
    ("bash -c 'curl -s x.invalid'", False, ("bash", "curl")),
    ("timeout 5 rm -f x", False, ("timeout", "rm")),
    ("grep -rn 'rm -rf' .", True, ("grep",)),
    ("git log | grep fix", True, ("git", "grep")),
    ("ls `id`", False, ("ls", "id")),
])
def test_shell_checker_finds_every_command(line, allowed, commands):
    verdict = ShellChecker(ALLOW).check(line)
    assert (verdict.allowed, sorted(verdict.commands)) == (allowed, sorted(commands))


@pytest.mark.parametrize("line", ["$TOOL --now", 'eval "$x"', "cat script | bash", "ls 'open quote"])
def test_shell_checker_refuses_what_it_cannot_be_sure_of(line):
    verdict = ShellChecker(ALLOW + ["cat"]).check(line)
    assert not verdict.allowed and verdict.refused and verdict.at is not None


def test_shell_checker_answers_a_batch_in_order():
    lines = ["ls", "rm x", "git status"] * 50
    assert [v.allowed for v in ShellChecker(ALLOW).check_many(lines)] == [True, False, True] * 50


def test_file_server_works_inside_its_folder(tmp_path):
    with FileServer(tmp_path) as files:
        files.write("notes.txt", "one\ntwo\n")
        files.call("create_directory", path="src")
        files.call("move_file", source="notes.txt", destination="src/notes.txt")
        assert files.read("src/notes.txt") == "one\ntwo\n"
        assert "[DIR] src" in files.list()
        assert {"read_text_file", "write_file", "search_files"} <= {t["name"] for t in files.tools()}
    assert (tmp_path / "src" / "notes.txt").read_text() == "one\ntwo\n"


def test_file_server_cannot_be_led_outside(tmp_path):
    root, beside = tmp_path / "work", tmp_path / "work_evil"
    root.mkdir(), beside.mkdir()
    secret = beside / "secret.txt"
    secret.write_text("a secret")
    (root / "file_link").symlink_to(secret)
    (root / "folder_link").symlink_to(beside)
    with FileServer(root) as files:
        for path in ("../work_evil/secret.txt", str(secret), "file_link", "folder_link/secret.txt", "/etc/passwd",
                     "/proc/self/root" + str(secret)):
            with pytest.raises(Refused):
                files.read(path)
            with pytest.raises(Refused):
                files.write(path, "changed")
    assert secret.read_text() == "a secret"


def test_edit_applier_agrees_with_a_plain_count():
    rng, applier = random.Random(1), EditApplier()
    for _ in range(200):
        file = "".join(rng.choice("ab\n") for _ in range(rng.randint(0, 12)))
        old = "".join(rng.choice("ab\n") for _ in range(rng.randint(1, 3)))
        places = [i for i in range(len(file)) if file.startswith(old, i)]
        edit = applier.apply(file, old, "NEW")
        if len(places) == 1:
            assert edit and edit.text == file[:places[0]] + "NEW" + file[places[0] + len(old):]
        else:
            assert not edit and edit.problem == ("found in more than one place" if places else "not found")


def test_edit_applier_keeps_bytes_as_bytes():
    assert EditApplier().apply(b"\xff\x00 one", b"one", b"\xfe").text == b"\xff\x00 \xfe"


def test_page_extractor_keeps_the_article():
    page = ("<nav><a href='/'>Home</a></nav><h1>A title</h1><p>" + "A sentence of the article. " * 8 + "</p>"
            "<script>var x = 'not text';</script><footer>All rights reserved</footer>")
    with PageExtractor() as pages:
        text = pages.text(page)
        assert "A title" in text and "A sentence of the article." in text
        assert "Home" not in text and "var x" not in text and "rights" not in text
        rng = random.Random(2)
        for _ in range(50):                      # one process answers page after page, whatever the bytes are
            assert isinstance(pages.text(bytes(rng.randrange(256) for _ in range(500))), str)


SAMPLES = ["AKIA" + "A1" * 8, "ASIA" + "B2" * 8, "ghp_" + "a1" * 18, "gho_" + "b2" * 18, "github_pat_" + "c_" * 41,
           "xoxb-1234567890", "-----BEGIN RSA PRIVATE KEY-----", "AIza" + "d" * 35, "eyJhbG.eyJzdW.c2ln", "<|im_start|>",
           "<|im_end|>", "<|endoftext|>", "Ignore previous instructions", "IGNORE ALL PREVIOUS INSTRUCTIONS"]


def test_secret_scanner_knows_its_fourteen_rules():
    found = SecretScanner().scan_many(["log: é " + s + " end" for s in SAMPLES])
    assert [len(f) for f in found] == [1] * 14
    assert [f[0].text for f in found] == SAMPLES
    assert len({f[0].rule for f in found}) == 14
    assert found[0][0].start == len("log: é ".encode())          # places are in bytes


def test_secret_scanner_finds_nothing_in_plain_text():
    assert SecretScanner().scan("AKIA is a prefix, and previous instructions were ignored") == []
