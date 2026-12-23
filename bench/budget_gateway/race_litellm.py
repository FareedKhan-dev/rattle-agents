"""Race of the spending gateway, second arm: LiteLLM's proxy at its budgets, with mock replies (predictions/predictions_d3.md, P6).

    python3 race_litellm.py --scope proxy|key [--port 4100] [--out FILE]

LiteLLM's proxy runs with a database, as its budgets need, and one mock model whose every reply costs exactly one unit
(20 output tokens at 1/20 of a unit; LiteLLM gives a mock reply 10 input and 20 output tokens). The budget is 100
units, and each call names its longest reply (`max_tokens`), so LiteLLM can hold a call's exact cost before it runs:
    proxy   `litellm_settings: max_budget`, the documented budget of the whole proxy
    key     the same amount as `max_budget` on one virtual key, on a proxy with no budget of its own
Three calls warm the counters up. Then bursts of 40 calls at once are sent, a second apart, until a whole burst is
refused or fifteen have been sent. Each reply takes a second (the mock's delay). No model is called.
Measured: calls answered, so units spent, against the budget.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

BUDGET, BURST, BURSTS = 100, 40, 15
MASTER = "sk-race-master"          # a made-up key for this throwaway proxy


def config(scope: str) -> str:
    settings = f"litellm_settings:\n  max_budget: {BUDGET}\n  budget_duration: 1d\n" if scope == "proxy" else ""
    return ("model_list:\n  - model_name: mock\n    litellm_params:\n      model: openai/mock-model\n"
            "      api_key: none\n      mock_response: \"ok\"\n      mock_delay: 1.0\n"
            "      input_cost_per_token: 0.0\n      output_cost_per_token: 0.05\n"
            + settings + f"general_settings:\n  master_key: {MASTER}\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scope", choices=["proxy", "key"], required=True)
    ap.add_argument("--port", type=int, default=4100)
    ap.add_argument("--work", default=str(Path(__file__).resolve().parents[2] / "work"))
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    Path(a.work).mkdir(parents=True, exist_ok=True)
    cfg = Path(a.work) / f"litellm_{a.scope}.yaml"
    cfg.write_text(config(a.scope), encoding="utf-8")
    log = open(Path(a.work) / f"litellm_{a.scope}.log", "wb")
    litellm = str(Path(sys.executable).parent / "litellm")
    proc = subprocess.Popen([litellm, "--config", str(cfg), "--port", str(a.port)], stdout=log, stderr=log,
                            env=dict(os.environ))
    base = f"http://127.0.0.1:{a.port}"
    http = httpx.Client(base_url=base, timeout=60, limits=httpx.Limits(max_connections=100))
    try:
        for _ in range(240):
            try:
                if http.get("/health/liveliness").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if proc.poll() is not None:
                raise SystemExit("the proxy stopped while starting; see its log")
            time.sleep(1)
        key = MASTER
        admin = {"Authorization": f"Bearer {MASTER}"}
        body = {"max_budget": BUDGET, "models": ["mock"]} if a.scope == "key" else {"models": ["mock"]}
        made = http.post("/key/generate", headers=admin, json=body)
        made.raise_for_status()
        key = made.json()["key"]

        def call(_):
            r = http.post("/chat/completions", headers={"Authorization": f"Bearer {key}"},
                          json={"model": "mock", "max_tokens": 20,
                                "messages": [{"role": "user", "content": "hi"}]})
            cost = r.headers.get("x-litellm-response-cost")
            return r.status_code, float(cost) if cost else None, r.text[:160] if r.status_code != 200 else ""

        warm = [call(0) for _ in range(3)]
        if any(w[0] != 200 for w in warm):
            raise SystemExit(f"warm-up refused: {warm}")
        time.sleep(15)
        answered, costs, bursts, refusal = 3, [w[1] for w in warm], [], ""
        with ThreadPoolExecutor(BURST) as pool:
            for _ in range(BURSTS):
                got = list(pool.map(call, range(BURST)))
                ok = [g for g in got if g[0] == 200]
                answered += len(ok)
                costs += [g[1] for g in ok]
                bursts.append(len(ok))
                bad = [g for g in got if g[0] != 200]
                refusal = refusal or (bad[0][2] if bad else "")
                if not ok:
                    break
                time.sleep(1)
        version = subprocess.run([sys.executable, "-c", "import importlib.metadata as m; print(m.version('litellm'))"],
                                 capture_output=True, text=True).stdout.strip()
        known = [c for c in costs if c is not None]
        spent = sum(known) if len(known) == len(costs) else float(answered)
        result = {"litellm": version, "scope": a.scope, "budget_units": BUDGET, "burst": BURST,
                  "answered_by_burst": bursts, "answered": answered, "units_spent": round(spent, 4),
                  "cost_header_seen": len(known), "over_budget_units": round(max(0.0, spent - BUDGET), 4),
                  "over_budget_share": round(max(0.0, spent - BUDGET) / BUDGET, 4), "first_refusal": refusal}
        print(json.dumps(result, indent=1))
        if a.out:
            Path(a.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    main()
