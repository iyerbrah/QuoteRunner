"""
Advice eval: do the memo's rules raise the flags a broker would, and only those?

For each sample packet (app/samples/*: the roofer, the daycare, Golden Kitchen) plus one
variant, the application is the packet's ground truth (as if extraction, the owner chat
and the broker all got it right, so this measures the rules alone), the claims are the
packet's loss-run rows, and the quotes are a hand-written synthetic set. Golden Kitchen's
set reproduces the live case: $8,880, valid until 01/13/2027, for a 01/24/2027 start,
against $22,140 expiring, with 2 open claims.

The expected flags and recommendation were written by hand from the facts, before
looking at what the rules return, except kitchen_fire_suppression: that one was added with
its rule, as the gap advice-1 named (see the report's limitations). Pure Python, no model
calls, free to run:

    .venv/bin/python -m evals.advice_eval        writes evals/reports/advice-<n>.json
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from app.agent import advice
from app.agent.workflow import Claim, Source, SubmissionState, set_answer
from evals.packets import SAMPLE_PACKETS, build_packets
from evals.run import git_commit

REPORTS_DIR = Path(__file__).parent / "reports"


class AdviceCase(BaseModel):
    id: str
    packet: int                          # evals.packets id
    title: str
    changes: dict = {}                   # answers changed from the packet's truth, for variants
    quotes: list[dict]
    expected: list[str]                  # flag ids: code, or code:carrier for a quote check
    recommend: Optional[str]             # the carrier slug, or None


def q(carrier, premium, expires_on, occ, agg, deductible=1_000, exclusions=(), status="quoted", **extra) -> dict:
    return {"carrier": carrier, "carrier_name": carrier.title(), "status": status, "premium": premium,
            "expires_on": expires_on, "limit_per_occurrence": occ, "limit_aggregate": agg,
            "deductible": deductible, "exclusions": list(exclusions), **extra}


CASES = [
    # Roofer, FL, 20 staff, 4 vehicles, 45 ft roofs, 60% subcontracted. Expiring $15,800, $1,000 deductible,
    # $1M/$2M, starts 02/04/2027. Claims 07/2023 $5,400 and 08/2025 $45,200, both closed: one in the 3-year
    # window, no open claims, nothing at or over $50,000, nothing in the latest year.
    AdviceCase(id="roofing", packet=4, title="Pioneer Roofing Co",
               quotes=[q("granite", 14_200, "03/06/2027", 1_000_000, 2_000_000,
                         exclusions=["Exterior insulation and finish systems (EIFS)"]),
                       q("ridgeline", 16_900, "03/01/2027", 1_000_000, 2_000_000, deductible=2_500,
                         exclusions=["Residential tract housing (more than 25 units)"],
                         retried="Resubmitted with a $2,500 deductible (approved up to $2,500)"),
                       q("harborline", 22_000, "03/01/2027", 1_000_000, 2_000_000,
                         exclusions=["Work above 3 stories"])],
               expected=["products_completed_ops", "workers_comp", "commercial_auto", "roof_height",
                         "subcontractor_certificates", "deductible_above_request:ridgeline",
                         "premium_far_above_expiring:harborline"],
               recommend="granite"),
    # Daycare, SC, 21 staff, no vehicles, no pool. Expiring $16,720, starts 03/06/2027. Claims 12/2023 and
    # 03/2024, both closed and small; only the second is in the 3-year window.
    AdviceCase(id="daycare", packet=9, title="Golden Learning Center",
               quotes=[q("lakeside", 15_900, "04/05/2027", 1_000_000, 2_000_000,
                         exclusions=["Abuse and molestation"]),
                       q("granite", 9_400, "02/20/2027", 1_000_000, 2_000_000,
                         exclusions=["Abuse and molestation (sublimit $100,000)"])],
               expected=["abuse_molestation", "workers_comp", "quote_expires_before_effective:granite",
                         "premium_far_below_expiring:granite"],
               recommend="lakeside"),
    # Golden Kitchen, the live case. Restaurant, MT, 9 staff, beer and wine (10% of sales), no delivery.
    # Expiring $22,140, $2M/$4M, starts 01/24/2027. Claims: 10/2023 $31,400 closed, 10/2024 $32,100 open,
    # 11/2025 $43,900 closed, 02/2026 $57,600 open: 3 in the window, 2 open, one over $50,000, and the latest
    # year ($57,600) well above the two before (avg $38,000).
    AdviceCase(id="restaurant", packet=18, title="Golden Kitchen (live case)",
               quotes=[q("granite", 8_880, "01/13/2027", 2_000_000, 4_000_000, exclusions=["Liquor liability"]),
                       q("lakeside", 16_400, "02/23/2027", 1_000_000, 2_000_000, exclusions=["Liquor liability"]),
                       q("prairie", 19_500, "02/20/2027", 2_000_000, 4_000_000, exclusions=["Liquor liability"]),
                       q("harborline", 24_800, "02/23/2027", 2_000_000, 4_000_000,
                         exclusions=["Assault and battery"])],
               expected=["liquor_liability", "workers_comp", "quote_expires_before_effective:granite",
                         "premium_far_below_expiring:granite", "limits_changed:lakeside", "open_claims",
                         "claim_frequency", "loss_trend", "large_loss", "kitchen_fire_suppression"],
               recommend="prairie"),
    # The same restaurant delivering through apps (the owner-chat miss), before any carrier has quoted:
    # one declined. No quote checks, nothing to recommend.
    AdviceCase(id="restaurant-delivery-apps", packet=18, title="Golden Kitchen, delivering through apps",
               changes={"offers_delivery": True, "delivery_method": "third-party apps"},
               quotes=[q("harborline", None, "", None, None, status="declined")],
               expected=["liquor_liability", "workers_comp", "hired_non_owned_auto", "open_claims",
                         "claim_frequency", "loss_trend", "large_loss", "kitchen_fire_suppression"],
               recommend=None),
]


def case_state(case: AdviceCase, packet) -> SubmissionState:
    """The submission as the broker would have it: the packet's facts, each cited to the document that states
    it (the owner chat for facts only the owner gave), and its loss-run rows."""
    files = {name: name.rsplit(".", 1)[0].split("-")[-1] for name, _ in packet.documents}  # ...-prior-policy
    kinds = {"email": "Email", "policy": "Prior policy", "run": "Loss run"}
    state = SubmissionState()
    for field, value in {**packet.truth, **case.changes}.items():
        file = next((f for f in files if field in packet.rendered.get(f, {}) and files[f] == "policy"), None) \
            or next((f for f in files if field in packet.rendered.get(f, {})), None)
        source = (Source(kind="document", document_name=file, document_kind=kinds.get(files[file], ""),
                         page=1 if file.endswith(".pdf") else None, quote=packet.rendered[file][field][0])
                  if file else Source(kind="owner", message=1))
        set_answer(state, field, value, source)
    loss_run = next((f for f in files if files[f] == "run"), "loss run")
    state.claims = [Claim(date_of_loss=c["date"], description=c["type"], incurred_usd=c["incurred"],
                          status="open" if c["open"] else "closed",
                          source=Source(kind="document", document_name=loss_run, document_kind="Loss run", page=1))
                    for c in packet.claims]
    state.quotes = case.quotes
    return state


def score(expected: set[str], got: set[str]) -> dict:
    hits = expected & got
    return {"n_expected": len(expected), "n_got": len(got), "true_positives": len(hits),
            "precision": len(hits) / len(got) if got else 1.0,
            "recall": len(hits) / len(expected) if expected else 1.0}


def run_eval() -> dict:
    packets = {p.id: p for p in build_packets()}
    rows = []
    for case in CASES:
        memo = advice.build_memo(case_state(case, packets[case.packet]))
        got = [f.id for f in memo.flags]
        expected = set(case.expected)
        rows.append({"id": case.id, "packet": case.packet, "title": case.title,
                     "expected": sorted(expected), "got": sorted(got),
                     "missed": sorted(expected - set(got)), "extra": sorted(set(got) - expected),
                     **score(expected, set(got)),
                     "recommend_expected": case.recommend, "recommend_got": memo.recommendation.carrier,
                     "recommendation_ok": memo.recommendation.carrier == case.recommend,
                     "recommendation_reasons": memo.recommendation.reasons,
                     "flags": [f.model_dump() for f in memo.flags]})
    totals = score({f"{r['id']}/{i}" for r in rows for i in r["expected"]},
                   {f"{r['id']}/{i}" for r in rows for i in r["got"]})
    summary = {"cases": len(rows), **totals,
               "recommendations_correct": sum(r["recommendation_ok"] for r in rows),
               "missed": [f"{r['id']}: {m}" for r in rows for m in r["missed"]],
               "extra": [f"{r['id']}: {m}" for r in rows for m in r["extra"]]}
    return {"created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "config": {"git_commit": git_commit(), "samples": {k: v[0] for k, v in SAMPLE_PACKETS.items()},
                       "thresholds": {"premium_swing": advice.PREMIUM_SWING, "large_loss_usd": advice.LARGE_LOSS_USD,
                                      "frequent_claims": advice.FREQUENT_CLAIMS,
                                      "trend_factor": advice.TREND_FACTOR},
                       "application": "packet ground truth; quotes synthetic, written by hand"},
            "limitations": ["The expected flags were written by the same author as the rules, from the same "
                            "reading of the facts, so this checks the rules do what they say, not that a "
                            "second broker would agree.",
                            "The application is the packet's ground truth: extraction and owner-chat errors "
                            "are measured by the docs and chat evals, not here.",
                            "4 cases, 3 industries: too few to say anything about precision on unseen "
                            "businesses.",
                            "kitchen_fire_suppression was added to both Golden Kitchen cases' expected flags "
                            "in the same change that added the rule, by the same author: it was the known gap "
                            "in advice-1 (deep fryers and a grease-fire claim, so a broker asks about the hood "
                            "system), so its passing here shows the rule fires, not that it was predicted."],
            "summary": summary, "cases": rows}


def next_path() -> Path:
    numbers = [int(p.stem.split("-")[1]) for p in REPORTS_DIR.glob("advice-*.json") if p.stem.split("-")[1].isdigit()]
    return REPORTS_DIR / f"advice-{max(numbers, default=0) + 1}.json"


def main() -> dict:
    report = run_eval()
    path = next_path()
    REPORTS_DIR.mkdir(exist_ok=True)
    path.write_text(json.dumps(report, indent=2) + "\n")
    s = report["summary"]
    for r in report["cases"]:
        print(f"  {r['id']:<26} precision {r['precision']:.0%}  recall {r['recall']:.0%}  "
              f"recommend {r['recommend_got']} ({'ok' if r['recommendation_ok'] else 'expected ' + str(r['recommend_expected'])})")
    print(f"\nPrecision {s['precision']:.1%} · recall {s['recall']:.1%} · "
          f"{s['recommendations_correct']}/{s['cases']} recommendations · {path}")
    for line in s["missed"]:
        print(f"  missed {line}")
    for line in s["extra"]:
        print(f"  extra  {line}")
    return report


if __name__ == "__main__":
    main()
