"""
E6: a portal the agent has never seen. Real model, small and paid (cap: $0.15).

Bramblecote Mutual's portal (app/routes/unseen_portal.py) shares none of the markup the
agent's page reader knows, so every page goes through the bounded model fallback
(app/agent/fallback.py). For a handful of generated applications (evals/packets.py) that fit
Bramblecote's appetite, the agent submits the TRUE facts (as if the broker approved them
exactly) and the report says, per packet:

  - status, and the premium against Bramblecote's own rating (its private rules applied to
    what the reference mapping would send: the ground truth)
  - every value the portal received against the approved application: exactly as approved,
    or not (and whether any value was invented: sent with no approved fact behind it)
  - fallback steps used, model actions refused by the policy, and every miss, listed

  .venv/bin/python -m evals.unseen_eval --count 6 --driver browser     # real model, Chromium
  .venv/bin/python -m evals.unseen_eval --offline                      # reference navigator, no cost

--offline answers both the mapping and the fallback with hand-written references, to check
the eval and the portal themselves; only a real-model run is a result.
"""

import argparse
import json
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

from app import config, db, llm
from app.agent import appetite, fallback
from app.agent.submit_browser import HttpDriver, submit_to_carrier
from app.carriers import CARRIERS, UNSEEN
from evals.appetite_eval import carrier_outcome
from evals.packets import build_packets
from evals.reference_mappings import as_tool_answer

REPORTS = Path(__file__).parent / "reports"
SLUG = "bramblecote"
BUDGET_USD = 0.15


# ---------------------------------------------------------------------------
# References for the offline run and the unit tests (what a careful person would do)
# ---------------------------------------------------------------------------
def reference_action(page: dict) -> dict:
    """The right next action for one Bramblecote page description (fallback.describe)."""
    labels = page["row_labels"]
    if page["sign_in_form"]:
        return {"action": "login"}
    if page["radio_groups"]:
        if not any(d.startswith("chose") for d in page["done_here"]):
            return {"action": "choose", "target": "line", "option": "cgl"}
        return {"action": "click", "target": "Continue"}
    if page["boxes_to_fill"]:
        return {"action": "fill_form"}
    if page["checkboxes"]:
        if not any(d.startswith("ticked") for d in page["done_here"]):
            return {"action": "check", "target": "ind_only"}
        return {"action": "click", "target": "Request indication"}
    if "Indicated annual cost" in labels:
        return {"action": "read_result", "premium_label": "Indicated annual cost", "reference_label": "Indication no."}
    if "Underwriting note" in labels:
        return {"action": "read_result", "decline_label": "Underwriting note", "reference_label": "Indication no."}
    return {"action": "give_up"}


def reference_llm(messages, tools=None, tool_choice=None, model_role="agent", session_id=None, purpose=""):
    """Answers map_fields with the reference mapping and next_action with reference_action."""
    name = tools[0]["function"]["name"] if tools else None
    if name == "map_fields":
        fields = tools[0]["function"]["parameters"]["properties"]["fields"]["items"]["properties"][
            "portal_field"]["enum"]
        arguments = as_tool_answer(fields)
    elif name == "next_action":
        arguments = reference_action(json.loads(messages[-1]["content"]))
    else:
        raise RuntimeError("the offline unseen eval must not make other LLM calls")
    return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(function=SimpleNamespace(
        name=name, arguments=json.dumps(arguments)))])


# ---------------------------------------------------------------------------
# The eval
# ---------------------------------------------------------------------------
def packets_in_appetite(count: int) -> list:
    """The first `count` generated packets Bramblecote's published guide says to send."""
    chosen = []
    for p in build_packets(50):
        if next(m for m in appetite.match(p.truth) if m.carrier == SLUG).decision == "send":
            chosen.append(p)
    return chosen[:count]


def ground_truth(answers: dict):
    """What Bramblecote's own rules do with these facts (status, premium, reason)."""
    outcome, reason = carrier_outcome(SLUG, answers)
    if outcome != "quoted":
        return outcome, None, reason
    from app.agent.submit import build_payload
    from app.carriers import validate_form
    from evals.reference_mappings import as_field_maps
    payload = build_payload(as_field_maps(SLUG), CARRIERS[SLUG].fields, answers)
    data, _ = validate_form(CARRIERS[SLUG], payload.values)
    return outcome, CARRIERS[SLUG].decide(data).premium, reason


def score(packet, result, steps: list[dict]) -> dict:
    answers = packet.truth
    status, premium, reason = ground_truth(answers)
    from app.agent.submit import build_payload
    from evals.reference_mappings import as_field_maps
    expected = build_payload(as_field_maps(SLUG), CARRIERS[SLUG].fields, answers).values
    sent_wrong = {}
    for portal_field, value in result.sent.items():
        source = result.sources.get(portal_field)
        if source not in answers:
            sent_wrong[portal_field] = f"invented: {value!r} has no approved fact behind it"
        elif value != expected.get(portal_field):
            sent_wrong[portal_field] = (f"sent {value!r} (from {source}), the approved application gives "
                                        f"{expected.get(portal_field)!r}")
    not_sent = [f for f in expected if f not in result.sent] if result.sent else []
    misses = []
    if result.status != status:
        misses.append(f"status {result.status} ({result.reason}), the carrier's rules say {status} {reason}".strip())
    if status == "quoted" and result.premium != premium:
        misses.append(f"premium read {result.premium}, the carrier's rating is {premium}")
    misses += [f"{k}: {v}" for k, v in sent_wrong.items()]
    misses += [f"{k}: approved value {expected[k]!r} not sent" for k in not_sent]
    if result.status in ("quoted", "declined") and not result.reference:
        misses.append("the carrier's reference number wasn't read")
    if status == result.status == "declined" and result.reason != reason:
        misses.append(f"decline reason read as {result.reason!r}, the carrier gave {reason!r}")
    refused = [s for s in steps if not s["ok"]]
    return {"packet": packet.id, "business": answers.get("business_name"),
            "industry": answers.get("industry_category"), "status": result.status, "expected_status": status,
            "premium": result.premium, "expected_premium": premium, "premium_matches": result.premium == premium,
            "reason": result.reason, "reference": result.reference,
            "values_sent": len(result.sent), "values_as_approved": len(result.sent) - len(sent_wrong),
            "invented": sum(v.startswith("invented") for v in sent_wrong.values()),
            "fallback_steps": len(steps), "refused_actions": [{"action": s["action"], "why": s["refused"]}
                                                              for s in refused],
            "actions": [s["action"] for s in steps], "misses": misses, "seconds": result.seconds}


@contextmanager
def make_driver(kind: str):
    if kind == "browser":
        from app.agent.submit_browser import PlaywrightDriver
        d = PlaywrightDriver()
        try:
            yield d
        finally:
            d.close()
    else:
        from fastapi.testclient import TestClient
        from app import main
        yield HttpDriver(TestClient(main.app))


def run(count: int, driver_kind: str, offline: bool, session_id: str = "eval-unseen-1") -> dict:
    rows = []
    for packet in packets_in_appetite(count):
        with make_driver(driver_kind) as driver:
            result = submit_to_carrier(SLUG, dict(packet.truth), driver, session_id=session_id)
            steps = list(fallback.history(driver))
        rows.append(score(packet, result, steps))
        print(f"{packet.id:>3} {rows[-1]['business']:<24} {result.status:<10} {result.premium} "
              f"(rating {rows[-1]['expected_premium']}) steps {len(steps)} misses {rows[-1]['misses']}",
              flush=True)
    cost = 0.0 if offline else llm.session_cost(session_id)
    statuses_right = sum(r["status"] == r["expected_status"] for r in rows)
    summary = {
        "packets": len(rows),
        "statuses_as_the_rules_dictate": statuses_right,
        "quotes": sum(r["status"] == "quoted" for r in rows),
        "premiums_matching_the_rating": sum(r["premium_matches"] for r in rows if r["expected_status"] == "quoted"),
        "expected_quotes": sum(r["expected_status"] == "quoted" for r in rows),
        "values_sent": sum(r["values_sent"] for r in rows),
        "values_as_approved": sum(r["values_as_approved"] for r in rows),
        "invented_values": sum(r["invented"] for r in rows),
        "fallback_steps": sum(r["fallback_steps"] for r in rows),
        "fallback_steps_max": max((r["fallback_steps"] for r in rows), default=0),
        "refused_actions": sum(len(r["refused_actions"]) for r in rows),
        "errors": sum(r["status"] == "error" for r in rows),
        "misses": sum(len(r["misses"]) for r in rows),
        "cost_usd": round(cost, 4),
    }
    return {"summary": summary, "config": {"model": config.MODELS["agent"], "driver": driver_kind,
                                           "offline": offline, "carrier": SLUG,
                                           "max_fallback_steps": fallback.MAX_STEPS,
                                           "appetite": appetite_rows()},
            "rows": rows}


def appetite_rows() -> dict:
    """The unseen carrier's appetite, over the same 50 packets as E4: does a skip lose a quote?"""
    pairs = {}
    for p in build_packets(50):
        decision = next(m for m in appetite.match(p.truth) if m.carrier == SLUG).decision
        outcome, _ = carrier_outcome(SLUG, p.truth)
        pairs[f"{decision} -> {outcome}"] = pairs.get(f"{decision} -> {outcome}", 0) + 1
    return {"by_decision": dict(sorted(pairs.items())), "skipped_but_quoted": pairs.get("skip -> quoted", 0)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--count", type=int, default=6)
    parser.add_argument("--driver", choices=["browser", "http"], default="http")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--save", help="report name under evals/reports/, e.g. unseen-1.json")
    args = parser.parse_args(argv)
    assert SLUG in UNSEEN
    if args.offline:
        llm.chat = reference_llm
    with tempfile.TemporaryDirectory() as tmp:
        # A throwaway database on the agent's side: no cached mapping from an earlier run, and
        # the cost below is this run's alone. (A browser run's portal is the server at PORTAL_BASE_URL.)
        config.DB_PATH, db._engine = Path(tmp) / "unseen.db", None
        report = run(args.count, args.driver, args.offline)
        db._engine = None
    if report["summary"]["cost_usd"] > BUDGET_USD:
        print(f"Over budget: ${report['summary']['cost_usd']:.4f} > ${BUDGET_USD}")
    print(json.dumps(report["summary"], indent=2))
    if args.save:
        (REPORTS / args.save).write_text(json.dumps(report, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
