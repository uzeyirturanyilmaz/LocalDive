"""Score the text router on real commands, against the running model (no desktop actions).

Run: .venv\\Scripts\\python.exe -m bench.route_eval [--repeat N]
Cases: bench/route_cases.json (from live usage). Each case checks the parts that matter:
intent, tools used / never used, Spotify/YouTube site, media key, creative flag, and whether the
tools alone would finish the request (localdive.intent.covers, the same check the service uses).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CASES = Path(__file__).with_name("route_cases.json")


def check(decision, expect: dict, text: str) -> list[str]:
    from localdive.intent import covers

    names = [c["name"] for c in decision.tool_calls]
    problems = []
    if "intent" in expect and decision.intent != expect["intent"]:
        problems.append(f"intent {decision.intent} (beklenen {expect['intent']})")
    if "intent_any" in expect and decision.intent not in expect["intent_any"]:
        problems.append(f"intent {decision.intent} (beklenen {expect['intent_any']})")
    if "tools_any" in expect and not set(names) & set(expect["tools_any"]):
        problems.append(f"araçlar {names} (beklenen biri: {expect['tools_any']})")
    for name in expect.get("tools_none", []):
        if name in names:
            problems.append(f"istenmeyen araç: {name}")
    if "site" in expect:
        sites = [c["args"].get("site") for c in decision.tool_calls if c["name"] == "web_search"]
        if expect["site"] not in sites and decision.needs_vision is False:
            problems.append(f"arama sitesi {sites} (beklenen {expect['site']})")
    if "media" in expect:
        keys = [c["args"].get("action") for c in decision.tool_calls if c["name"] == "media"]
        if keys != [expect["media"]]:
            problems.append(f"medya {keys} (beklenen {expect['media']})")
    if expect.get("not_creative") and decision.creative:
        problems.append("yaratıcı yazı sandı")
    if "creative" in expect and decision.creative is not expect["creative"]:
        problems.append(f"creative={decision.creative}")
    if "arg_contains" in expect:
        blob = json.dumps([c["args"] for c in decision.tool_calls], ensure_ascii=False).casefold()
        if expect["arg_contains"] not in blob:
            problems.append(f"argümanlarda '{expect['arg_contains']}' yok: {blob}")
    if "complete" in expect and decision.intent == "task":
        complete = bool(decision.tool_calls) and not decision.needs_vision and covers(text, decision.tool_calls)
        if complete is not expect["complete"]:
            problems.append(f"araçlarla bitmiş sayılır mı: {complete} (beklenen {expect['complete']})")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="LocalDive yönlendirici ölçümü")
    ap.add_argument("--repeat", type=int, default=1, help="her durumu kaç kez dene (model kararlılığı)")
    args = ap.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    from localdive.config import load_settings
    from localdive.intent import route
    from localdive.llm import LLM

    llm = LLM(load_settings())
    llm.external = True  # use the running llama-server; never start or restart one here
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    passed, total, times, rows = 0, 0, [], []
    for case in cases:
        for _ in range(args.repeat):
            t = time.perf_counter()
            decision = route(case["text"], llm, case.get("context", {}))
            times.append(time.perf_counter() - t)
            problems = check(decision, case["expect"], case["text"])
            total += 1
            passed += not problems
            rows.append({"text": case["text"], "ok": not problems, "problems": problems,
                         "intent": decision.intent, "tools": decision.tool_calls,
                         "needs_vision": decision.needs_vision, "task_text": decision.task_text})
            mark = "✓" if not problems else "✗"
            print(f"{mark} {case['text'][:60]:60} {'; '.join(problems)}")
    print(f"\n{passed}/{total} doğru | ortalama {sum(times) / len(times):.2f} sn")
    out = ROOT / "bench" / "results"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"route_eval_{time.strftime('%Y%m%d_%H%M%S')}.json").write_text(
        json.dumps({"passed": passed, "total": total, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
