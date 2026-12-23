"""Race of the context packer against shortening the history the usual ways (predictions/predictions_d3.md, P3).

    python3 race_packer.py BINARY [--seed 3] [--sessions 40] [--turns 40] [--out FILE]

Every arm gets the same generated sessions (`pack_bench.session`), written as plain OpenAI-style messages that never
change from one turn to the next, and the same byte budget. After every turn each arm writes the prompt it would send:
    ours    the packer service, given back the cutoff of its last reply
    trim    LangChain's `trim_messages`, strategy "last" with the system message kept (it drops the oldest messages)
    clear   LangChain's `ClearToolUsesEdit` at its defaults, with the budget as its trigger (past it, every tool result
            but the last three becomes "[cleared]")
The last two are written with `json.dumps`.

Measured from the second turn on: the bytes a prompt shares with the start of the previous one, which is what a prefix
cache can reuse, as a share of all prompt bytes. It is given over every turn, and over the turns where the untouched
history no longer fits the budget (before that, no arm shortens anything).
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pack_bench import Num, Obj, run, session  # noqa: E402

BUDGET, LOW, CAP = 48_000, 28_800, 8_000   # bytes: about 12,000 tokens, packed down to 60% of it


def plain(v):
    if isinstance(v, Num):
        return float(v.text) if any(c in v.text for c in ".eE") else int(v.text)
    if isinstance(v, Obj):
        return {k: plain(x) for k, x in v}
    if isinstance(v, list):
        return [plain(x) for x in v]
    return v


def openai_messages(history: list[dict]) -> list[dict]:
    """The bench's messages as a harness would keep them: each tool call's arguments one fixed JSON string."""
    out = []
    for m in history:
        m = dict(m)
        if "tool_calls" in m:
            m["tool_calls"] = [{"id": c["id"], "type": "function",
                                "function": {"name": c["name"],
                                             "arguments": json.dumps({k: plain(x) for k, x in c["args"]})}}
                               for c in m["tool_calls"]]
        out.append(m)
    return out


def text(messages) -> bytes:
    return json.dumps(messages, ensure_ascii=False).encode("utf-8")


def shared(a: bytes, b: bytes) -> int:
    """How many leading bytes a and b have in common."""
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[lo:mid] == b[lo:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def langchain_arms(args) -> dict:
    """The prompts of the two LangChain arms for one session."""
    states, budget = args
    from langchain_core.messages import convert_to_messages, convert_to_openai_messages, trim_messages

    def size(messages) -> int:
        return len(text(convert_to_openai_messages(messages)))

    try:
        from langchain.agents.middleware import ClearToolUsesEdit
    except ImportError:
        ClearToolUsesEdit = None
    trim, clear, kept, cleared_over = [], [], [], 0
    for state in states:
        messages = convert_to_messages(state)
        t = trim_messages(messages, max_tokens=budget, strategy="last", token_counter=size, include_system=True,
                          start_on=("human", "ai"), allow_partial=False)
        trim.append(text(convert_to_openai_messages(t)))
        kept.append((sum(m.type in ("human", "ai") for m in t), sum(m.type in ("human", "ai") for m in messages)))
        if ClearToolUsesEdit is not None:
            c = [m.model_copy(deep=True) for m in messages]
            ClearToolUsesEdit(trigger=budget).apply(c, count_tokens=size)
            prompt = text(convert_to_openai_messages(c))
            cleared_over += len(prompt) > budget
            clear.append(prompt)
    return {"trim": trim, "clear": clear, "trim_kept_last": kept[-1], "clear_over_budget": cleared_over}


def ours(binary: str, sessions: list[list[list[dict]]]) -> tuple[list[list[bytes]], int]:
    """The packer's prompts, a turn at a time over all sessions, each fed the cutoff of its last reply."""
    prompts: list[list[bytes]] = [[] for _ in sessions]
    cutoffs = [0] * len(sessions)
    over = 0
    for t in range(len(sessions[0])):
        requests = [json.dumps({"budget": BUDGET, "low": LOW, "cap": CAP, "cutoff": cutoffs[s],
                                "messages": sessions[s][t]}, ensure_ascii=False).encode() for s in range(len(sessions))]
        replies = run(binary, requests)
        if len(replies) != len(requests):
            raise RuntimeError(f"turn {t}: {len(replies)} replies for {len(requests)} requests")
        for s, reply in enumerate(replies):
            if reply[:1] != b"P":
                raise RuntimeError(f"session {s} turn {t}: {reply[:20]!r}")
            cutoffs[s] = int.from_bytes(reply[1:9], "little")
            over += int.from_bytes(reply[9:17], "little")
            prompts[s].append(reply[25:])
    return prompts, over


def score(prompts: list[list[bytes]], full: list[list[int]]) -> dict:
    """The reusable share, over every turn from the second and over the turns past the budget."""
    totals = {"all": [0, 0, 0, 0], "past_budget": [0, 0, 0, 0]}   # shared bytes, prompt bytes, turns, whole prefix kept
    longest = 0
    for s, turns in enumerate(prompts):
        for t in range(1, len(turns)):
            same, size = shared(turns[t - 1], turns[t]), len(turns[t])
            longest = max(longest, size)
            whole = same >= len(turns[t - 1]) - 1          # all but the closing bracket
            for name in ("all", "past_budget"):
                if name == "all" or full[s][t] > BUDGET:
                    totals[name][0] += same
                    totals[name][1] += size
                    totals[name][2] += 1
                    totals[name][3] += whole
    return {name: {"reusable_share": round(a / b, 4), "prompt_bytes": b, "turns": n, "turns_whole_prefix_kept": w}
            for name, (a, b, n, w) in totals.items()} | {"longest_prompt": longest}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("binary")
    ap.add_argument("--seed", type=int, default=3)
    ap.add_argument("--sessions", type=int, default=40)
    ap.add_argument("--turns", type=int, default=40)
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    r = random.Random(a.seed)
    sessions = [[openai_messages(h) for h in session(r, a.turns)] for _ in range(a.sessions)]
    full = [[len(text(h)) for h in s] for s in sessions]
    prompts, over = ours(a.binary, sessions)
    with mp.get_context("fork").Pool(min(20, mp.cpu_count())) as pool:
        lc = pool.map(langchain_arms, [(s, BUDGET) for s in sessions])
    last = [json.loads(p[-1]) for p in prompts]
    kept_ours = sum(m["role"] in ("user", "assistant") for p in last for m in p)
    all_talk = sum(m["role"] in ("user", "assistant") for s in sessions for m in s[-1])
    result = {
        "budget_bytes": BUDGET, "low_bytes": LOW, "tool_output_cap_bytes": CAP, "seed": a.seed,
        "sessions": a.sessions, "turns_each": a.turns,
        "history_bytes_at_end_median": sorted(f[-1] for f in full)[len(full) // 2],
        "ours": score(prompts, full) | {"turns_over_budget": over},
        "trim": score([x["trim"] for x in lc], full),
        "user_and_assistant_messages_at_end": {
            "in_history": all_talk, "ours": kept_ours, "trim": sum(x["trim_kept_last"][0] for x in lc)},
    }
    if lc[0]["clear"]:
        result["clear"] = score([x["clear"] for x in lc], full) | {
            "turns_over_budget": sum(x["clear_over_budget"] for x in lc)}
    print(json.dumps(result, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
