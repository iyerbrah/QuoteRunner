"""
E4: does appetite matching pick the right carriers? Offline, no LLM, no cost.

For each of the 50 generated applications (evals/packets.py ground truth) and
each carrier, compare:
  - what the matcher says from the carrier's PUBLISHED guide: send, skip, unsure
  - what the carrier actually does with that application: its private rules,
    fed exactly what the reference mapping would put in its portal

Hard bar: a "skip" never loses a quote (skipped_but_quoted == 0). Every
application the reference mapping fills must also pass the portal's own
checks (invalid == 0), or the eval itself is broken.

Also reported, for the README: how many submissions appetite saves against
"send to every carrier", and the hit ratio (quotes per submission) of each.

Run:  python -m evals.appetite_eval
"""

import argparse
import json
from collections import Counter
from pathlib import Path

from app.agent.appetite import match
from app.agent.submit import build_payload
from app.carriers import CARRIERS, UNSEEN, validate_form
from evals.packets import build_packets
from evals.reference_mappings import as_field_maps

REPORTS = Path(__file__).parent / "reports"
BARS = {"skipped_but_quoted": 0, "invalid": 0}


def carrier_outcome(slug: str, answers: dict) -> tuple[str, str]:
    """What this carrier would do with this application: (outcome, reason)."""
    carrier = CARRIERS[slug]
    payload = build_payload(as_field_maps(slug), carrier.fields, answers)
    if payload.unmatched:
        return "not_offered", payload.unmatched[0]
    if payload.missing:
        return "needs_info", ", ".join(text for _, text in payload.missing)
    data, errors = validate_form(carrier, payload.values)
    if errors:
        return "invalid", "; ".join(errors)
    decision = carrier.decide(data)
    return decision.status, decision.reason


def run(count: int = 50) -> dict:
    rows = []
    for packet in build_packets(count):
        for m in match(packet.truth):
            if m.carrier in UNSEEN:     # the unseen portal is reported on its own (evals/unseen_eval.py)
                continue
            outcome, reason = carrier_outcome(m.carrier, packet.truth)
            rows.append({"packet": packet.id, "industry": packet.truth.get("industry_category"),
                         "carrier": m.carrier, "decision": m.decision, "outcome": outcome,
                         "reasons": m.reasons, "carrier_reason": reason})
    pairs = Counter((r["decision"], r["outcome"]) for r in rows)
    sent = [r for r in rows if r["decision"] == "send"]
    everyone = [r for r in rows if r["outcome"] in ("quoted", "declined")]   # what "send to all" actually submits
    quoted = sum(r["outcome"] == "quoted" for r in rows)
    summary = {
        "applications": count,
        "pairs": len(rows),
        "decisions": dict(Counter(r["decision"] for r in rows)),
        "outcomes": dict(Counter(r["outcome"] for r in rows)),
        "by_decision": {f"{d} -> {o}": n for (d, o), n in sorted(pairs.items())},
        "skipped_but_quoted": pairs[("skip", "quoted")],
        "invalid": sum(r["outcome"] == "invalid" for r in rows),
        "quotes_available": quoted,
        "quotes_from_send": sum(r["outcome"] == "quoted" for r in sent),
        "submissions_send_only": len(sent),
        "submissions_send_all": len(everyone),
        "hit_ratio_send_only": round(sum(r["outcome"] == "quoted" for r in sent) / max(len(sent), 1), 3),
        "hit_ratio_send_all": round(quoted / max(len(everyone), 1), 3),
    }
    summary["passed"] = all(summary[k] <= v for k, v in BARS.items())
    return {"summary": summary, "bars": BARS,
            "problems": [r for r in rows if (r["decision"], r["outcome"]) == ("skip", "quoted")
                         or r["outcome"] == "invalid"],
            "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--count", type=int, default=50)
    parser.add_argument("--save", action="store_true", help="write evals/reports/appetite.json")
    args = parser.parse_args()
    report = run(args.count)
    print(json.dumps(report["summary"], indent=2))
    for p in report["problems"]:
        print("PROBLEM", p)
    if args.save:
        (REPORTS / "appetite.json").write_text(json.dumps(report, indent=1) + "\n")
    raise SystemExit(0 if report["summary"]["passed"] else 1)


if __name__ == "__main__":
    main()
