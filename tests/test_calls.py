"""The four parts that handle a model's tool calls."""
import socketserver
import threading
import time

import pytest

from rattle_agents import Dispatcher, GrammarMasks, ProgramError, ResultCache, StreamParser, Tokenizer

pytestmark = pytest.mark.programs


def written(name, **arguments):
    return (f"<tool_call>\n<function={name}>\n" + "".join(
        f"<parameter={k}>\n{v}\n</parameter>\n" for k, v in arguments.items()) + "</function>\n</tool_call>")


def test_stream_parser_reports_a_call_while_the_model_still_writes():
    reported = threading.Event()

    def stream():
        for c in "I will look.\n" + written("bash", command="ls")[:-len("\n</tool_call>")]:
            yield c
        assert reported.wait(10), "the call was not reported before the stream went on"
        yield "\n</tool_call>\n" + written("read", path="a.txt")

    calls = []
    for call in StreamParser().calls(stream()):
        calls.append(call)
        reported.set()
    assert [(c.name, c.arguments) for c in calls] == [("bash", {"command": "ls"}), ("read", {"path": "a.txt"})]


def test_stream_parser_skips_thinking_and_counts_broken_calls():
    parser = StreamParser(thinking=True)
    text = written("no", x=1) + "</think>" + written("yes", x=2) + "<tool_call>\n<function=\n>" + "<tool_call>\n<func"
    assert [c.name for c in parser.calls([text])] == ["yes"]
    assert parser.broken >= 1 and parser.ended_in == "a call"


def test_stream_parser_gives_back_the_error_of_a_broken_connection():
    def stream():
        yield written("bash", command="ls")
        raise ConnectionError("the model server went away")

    calls = StreamParser().calls(stream())
    assert next(calls).name == "bash"
    with pytest.raises(ConnectionError):
        next(calls)


class Tool(socketserver.StreamRequestHandler):
    def handle(self):
        for line in self.rfile:
            start = time.monotonic()
            time.sleep(0.05)
            self.server.log[line.decode().strip()] = (start, time.monotonic())
            self.wfile.write(b"done " + line)


@pytest.fixture
def tool():
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Tool) as server:
        server.daemon_threads, server.log = True, {}
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


def test_dispatcher_keeps_the_order_that_the_calls_need(tool):
    port = tool.server_address[1]
    after = {"a": [], "b": [], "c": ["a", "b"], "d": ["c"], "e": ["a"]}
    batch = [{"id": k, "port": port, "line": k, "after": v} for k, v in reversed(after.items())]
    with Dispatcher(workers=2, timeout=5) as tools:
        results = {r["id"]: r["reply"] for r in tools.run(batch)}
    assert results == {k: f"done {k}" for k in after}
    for call, needs in after.items():
        assert all(tool.log[call][0] >= tool.log[n][1] for n in needs)
    assert max(tool.log[k][0] for k in "ab") < min(tool.log[k][1] for k in "ab")      # independent calls overlap


def test_dispatcher_reports_a_dead_tool_and_what_waited_for_it(tool):
    port = tool.server_address[1]
    with Dispatcher(timeout=5) as tools:
        results = tools.run([{"id": "dead", "port": 1, "line": "x"}, {"id": "next", "port": port, "line": "y",
                                                                       "after": ["dead"]},
                             {"id": "fine", "port": port, "line": "z"}])
        assert [r.get("error") for r in results] == ["connect", "dependency failed", None]
        with pytest.raises(ProgramError):         # two calls that wait for each other, so nothing is sent
            tools.run([{"id": "p", "port": port, "line": "p", "after": ["q"]},
                       {"id": "q", "port": port, "line": "q", "after": ["p"]}])
    assert "p" not in tool.log and "q" not in tool.log


def test_result_cache_knows_one_call_in_many_spellings():
    with ResultCache(max_bytes=10_000) as cache:
        assert cache.put({"name": "get", "arguments": {"n": 1, "s": "é"}}, {"rows": [1, 2]})
        for text in ('{"arguments":{"s":"\\u00e9","n":1.0},"name":"get"}', '{"name":"get","arguments":{"n":10e-1,"s":"é"}}'):
            assert cache.get_text(text) == {"rows": [1, 2]}
        for text in ('{"name":"get","arguments":{"n":"1","s":"é"}}', '{"name":"get","arguments":{"n":1.01,"s":"é"}}'):
            assert cache.get_text(text, "not found") == "not found"
        assert not cache.put({"name": "get", "arguments": {"s": "é", "n": 1}}, "another result")
        assert not cache.put("big", "x" * 20_000)
        assert cache.size()[0] == 1


TOOLS = [{"name": "get", "parameters": {"properties": {"id": {"type": "integer"}, "how": {"enum": ["fast", "full"]}},
                                        "required": ["id"]}}, {"name": "get_user"}]


def test_grammar_masks_allow_a_valid_answer_token_by_token():
    answer = written("get", how="full", id=42) + "\n" + written("get_user")
    with GrammarMasks(TOOLS) as masks, Tokenizer() as tokenizer:
        so_far = ""
        for token in tokenizer.encode(answer):
            assert token in masks.mask(so_far), f"the mask refuses a token after {so_far!r}"
            so_far += tokenizer.decode([token])
        assert so_far == answer and masks.is_whole(answer) and not masks.is_whole(answer[:-1])


@pytest.mark.parametrize("wrong", ["<tool_call>\n<function=gets", "<tool_call>\n<function=get>\n</function>",
                                   "<tool_call>\n<function=get>\n<parameter=id>\nfour",
                                   "<tool_call>\n<function=get>\n<parameter=how>\nslow", "Sure, I will"])
def test_grammar_masks_stop_a_wrong_answer(wrong):
    with GrammarMasks(TOOLS) as masks:
        assert not masks.can_continue(wrong)
        with pytest.raises(ValueError):
            masks.mask(wrong)


def test_grammar_masks_say_which_parameters_they_know():
    with pytest.raises(ValueError, match="get.point is a object"):
        GrammarMasks([{"name": "get", "parameters": {"properties": {"point": {"type": "object"}}}}])
