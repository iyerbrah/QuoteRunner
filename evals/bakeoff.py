"""
The model bake-off: which is the cheapest model that does this job well enough?

Each candidate runs as the agent (the simulated owner stays on the pinned
model, so every candidate faces the same customer) on three smoke sets:

  docs     E1 extraction + E2 gap-fill on the first 10 packets
  chat     the original chat eval on the first 10 personas
  portals  the candidate learns the carrier portal mappings from scratch,
           then the docs run's approved applications are submitted
           (over HTTP: the browser adds nothing to what the model does)

The committed model-selection.json was measured at commit 6e4bd67, on the
first version of the portals (3 carriers, one page each). The pinned model is
re-checked on the final 5 multi-page portals by the full E5 run.

A candidate passes only if it meets every hard bar (below). The cheapest
candidate that passes is the one to pin in app/config.py. Results are saved
to evals/reports/model-selection.json.

  .venv/bin/python -m evals.bakeoff                 the candidates, cheapest first
  .venv/bin/python -m evals.bakeoff --only gpt-6-luna:none
"""

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from sqlmodel import Session, delete, func, select

from app import config, llm
from app.db import LLMCall, PortalMapping, get_engine, utc_now
from evals import docs_eval, quotes
from evals.packets import build_packets
from evals.personas import build_personas
from evals.run import git_commit, run_eval

REPORT = Path(__file__).parent / "reports" / "model-selection.json"
# Cheapest first (input/output prices per 1M tokens are in config.PRICES).
# All at reasoning "none": on Chat Completions these models only call tools with "none"
# (any other setting needs the Responses API; checked 13 Dec 2026, a 400 error says so).
CANDIDATES = [("gpt-6-luna", "none"), ("gpt-5.4-nano", "none"), ("gpt-5.4-mini", "none")]
SMOKE = 10

BARS = {
    "docs": docs_eval.BARS,
    "chat": {
        "accuracy": (">= 95%", lambda s: s["field_accuracy"] >= 0.95),
        "invented": ("== 0", lambda s: s["invented_values"] == 0),
        "completed": (">= 90%", lambda s: s["completion_rate"] >= 0.90),
    },
    "portals": {
        "values_correct": ("== 100%", lambda s: s["values_correct"] == 1.0),
        "invented_at_carrier": ("== 0", lambda s: s["invented_at_carrier"] == 0),
        "decisions_match": ("== 100%", lambda s: s["decisions_match"] == 1.0),
    },
}


def spend_since(start: datetime) -> float:
    with Session(get_engine()) as db:
        return float(db.exec(select(func.coalesce(func.sum(LLMCall.cost_usd), 0.0))
                             .where(LLMCall.created_at >= start)).one())


def judge(part: str, summary: dict) -> dict:
    return {name: {"bar": bar, "passed": bool(test(summary))} for name, (bar, test) in BARS[part].items()}


def run_candidate(model: str, reasoning: str) -> dict:
    config.MODELS["agent"] = model
    config.REASONING_BY_ROLE["agent"] = reasoning
    start = utc_now()
    t0 = time.perf_counter()
    print(f"\n=== {model} (reasoning {reasoning}) ===", flush=True)

    docs = docs_eval.run_docs_eval(build_packets(SMOKE), note=f"bake-off {model}", save=False)
    chat = run_eval(build_personas()[:SMOKE], workers=8, note=f"bake-off {model}", save_report=False)

    with Session(get_engine()) as db:           # learn the portal mappings from scratch
        db.exec(delete(PortalMapping))
        db.commit()
    applications = quotes.applications_from_report(docs)
    with quotes.drivers("http") as make_driver:
        rows, _ = quotes.replay(applications, make_driver, session_id=f"eval-bakeoff-portals-{int(time.time())}",
                                verbose=False)
    portals = quotes.summarize(rows, len(applications))
    portals["mapping_accuracy"] = quotes.mapping_accuracy()
    with Session(get_engine()) as db:           # don't leave a candidate's mapping in the cache
        db.exec(delete(PortalMapping))
        db.commit()

    chat_summary = {k: v for k, v in chat["summary"].items() if k not in ("per_field",)}
    # What went wrong, packet by packet and persona by persona, so a failed bar can be read.
    docs_problems = [{"packet": r["packet_id"], "error": r["error"],
                      **{k: r["extraction"][k] for k in ("invented", "wrong", "missed", "false_conflicts",
                                                          "unsupported_citations")},
                      "invented_values": {f: r["answers"].get(f) for f in r["extraction"]["invented"]},
                      "gapfill_invented": (r["gapfill"] or {}).get("invented", [])}
                     for r in docs["packets"]
                     if r["error"] or r["extraction"]["invented"] or r["extraction"]["wrong"]
                     or r["extraction"]["missed"] or r["extraction"]["unsupported_citations"]
                     or (r["gapfill"] or {}).get("invented")]
    chat_problems = [{"persona": c["result"]["persona_id"], "error": c["result"].get("error"),
                      **{k: c["result"][k] for k in ("invented", "wrong", "missed", "completed")}}
                     for c in chat["conversations"]
                     if c["result"].get("error") or c["result"]["invented"] or c["result"]["wrong"]
                     or c["result"]["missed"] or not c["result"]["completed"]]
    result = {
        "model": model, "reasoning": reasoning, "prices_per_1m": config.PRICES[model],
        "docs": {"summary": {k: v for k, v in docs["summary"].items() if k != "bars"},
                 "bars": docs["summary"]["bars"]},
        "chat": {"summary": chat_summary, "bars": judge("chat", chat["summary"])},
        "portals": {"summary": {k: v for k, v in portals.items() if k != "by_carrier"},
                    "bars": judge("portals", portals)},
        "problems": {"docs": docs_problems, "chat": chat_problems},
        "cost_usd": round(spend_since(start), 4),
        "minutes": round((time.perf_counter() - t0) / 60, 1),
    }
    result["passed"] = all(b["passed"] for part in ("docs", "chat", "portals") for b in result[part]["bars"].values())
    for part in ("docs", "chat", "portals"):
        failed = [n for n, b in result[part]["bars"].items() if not b["passed"]]
        print(f"  {part:<8} {'PASS' if not failed else 'FAIL ' + ', '.join(failed)}")
    print(f"  cost ${result['cost_usd']:.3f} · {result['minutes']} min", flush=True)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Find the cheapest model that passes every hard bar.")
    parser.add_argument("--only", action="append", help="model:reasoning, e.g. gpt-6-luna:none (repeatable)")
    parser.add_argument("--all", action="store_true", help="run every candidate, not just up to the first pass")
    args = parser.parse_args(argv)
    candidates = [tuple(c.split(":", 1)) for c in args.only] if args.only else CANDIDATES
    sim_model = config.MODELS["customer_sim"]

    results = []
    for model, reasoning in candidates:
        results.append(run_candidate(model, reasoning))
        if results[-1]["passed"] and not args.all:
            break
    chosen = next((r for r in results if r["passed"]), None)
    report = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rule": "Pin the cheapest candidate that passes every hard bar. Candidates run cheapest first.",
        "smoke_sets": {"packets": SMOKE, "personas": SMOKE},
        "simulated_owner_model": sim_model,
        "git_commit": git_commit(),
        "candidates": results,
        "chosen": {"model": chosen["model"], "reasoning": chosen["reasoning"]} if chosen else None,
    }
    REPORT.write_text(json.dumps(report, indent=2) + "\n")
    print(f"\nChosen: {report['chosen']} · total ${sum(r['cost_usd'] for r in results):.3f} · {REPORT}")
    return report


if __name__ == "__main__":
    main()
