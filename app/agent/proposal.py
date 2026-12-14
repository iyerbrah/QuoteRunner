"""
The client proposal: what the broker sends the owner once the quotes are in and the
broker has signed off the advice memo. Built in code from the carriers' answers and
the memo (no LLM), in the same PDF style as the application and the comparison.

  options side by side   carrier, premium, limits, deductible, valid until, notable exclusions
  recommendation         the memo's pick and its reasons (the broker signed it off)
  coverage gaps          the titles of the memo's coverage flags the broker didn't dismiss
  next steps             fixed wording: what the owner does to go ahead

Nothing here is bound or offered: it says so on every page.
"""

from typing import Optional

from app.agent.outputs import FONT, _Doc, comparison, latin, money
from app.agent.workflow import SubmissionState


def memo_of(state: SubmissionState) -> Optional[dict]:
    """The advice memo (lane 1's app.agent.advice) as a dict, or None if it isn't available."""
    try:
        from app.agent import advice
    except ImportError:
        return None
    memo = advice.build_memo(state)
    return memo.model_dump() if hasattr(memo, "model_dump") else dict(memo)


def as_dict(memo) -> dict:
    return memo.model_dump() if hasattr(memo, "model_dump") else dict(memo or {})


NEXT_STEPS = [
    "Tell your broker which option you'd like, or ask about anything here that isn't clear.",
    "Your broker confirms the details with the carrier and asks for the policy to be issued.",
    "Coverage starts only once the carrier confirms it in writing. Nothing in this proposal is bound.",
]


def options(state: SubmissionState) -> list[dict]:
    """The quoted options, cheapest first (comparison() already sorts them that way)."""
    return [r for r in comparison(state)["rows"] if r["status"] == "quoted"]


def coverage_gaps(memo: dict) -> list[dict]:
    dismissed = set(memo.get("dismissed") or [])
    # A flag's id is its code (plus the carrier for a quote check); the broker dismisses by id.
    return [f for f in memo.get("flags") or []
            if f.get("group") == "coverage" and (f.get("id") or f.get("code")) not in dismissed]


def us_date(iso: str) -> str:
    """'2027-01-24' -> '01/24/2027' (how the carriers write dates); anything else as it is."""
    parts = str(iso or "").split("-")
    return f"{parts[1]}/{parts[2]}/{parts[0]}" if len(parts) == 3 and all(x.isdigit() for x in parts) else str(iso or "")


def expiry_warnings(state: SubmissionState, memo: dict, shown: list[dict]) -> dict[str, str]:
    """carrier slug -> the sentence for an option whose quote runs out before the policy would
    start (the memo's quote_expires_before_effective flag, unless the broker dismissed it)."""
    dismissed = set(memo.get("dismissed") or [])
    flagged = {f.get("carrier") for f in memo.get("flags") or []
               if f.get("code") == "quote_expires_before_effective"
               and (f.get("id") or f"{f.get('code')}:{f.get('carrier')}") not in dismissed}
    start = us_date(state.answers.get("effective_date", ""))
    return {r["slug"]: f"This quote is valid until {r['expires_on']}, before the policy would start on {start}; "
                       f"your broker will ask the carrier for a later expiry."
            for r in shown if r["slug"] in flagged and r["expires_on"] and start}


def proposal_pdf(name: str, state: SubmissionState, memo) -> bytes:
    memo = as_dict(memo)
    quoted = options(state)
    req = comparison(state)["requested"]
    signed = memo.get("approved_at") or ""
    pdf = _Doc("Insurance proposal", f"Prepared for {name}" + (f" - reviewed by your broker {signed[:10]}" if signed else ""))

    pdf.section("What you asked for")
    pdf.set_font(FONT, "", 9)
    pdf.multi_cell(0, 4.5, latin(
        f"General liability: {money(req['limit_per_occurrence'])} each occurrence, {money(req['limit_aggregate'])} "
        f"aggregate, with a {money(req['deductible'])} deductible."), new_x="LMARGIN", new_y="NEXT")

    expiring: dict[str, str] = {}
    pdf.section(f"Your options ({len(quoted)})")
    if quoted:
        pdf.table(["Carrier", "Annual premium", "Each occurrence", "Aggregate", "Deductible", "Valid until"],
                  [[r["carrier"], money(r["premium"]), money(r["limit_per_occurrence"]), money(r["limit_aggregate"]),
                    money(r["deductible"]), r["expires_on"] or "-"] for r in quoted],
                  [44, 28, 30, 28, 26, 30])
        expiring = expiry_warnings(state, memo, quoted)
        for r in quoted:
            if r["slug"] in expiring:
                pdf.ln(1)
                pdf.set_font(FONT, "B", 8.5)
                pdf.multi_cell(0, 4.5, latin(f"{r['carrier']}: {expiring[r['slug']]}"), new_x="LMARGIN", new_y="NEXT")
        notes = memo.get("exclusion_notes") or {}
        for r in quoted:
            if not r["exclusions"]:
                continue
            pdf.ln(1)
            pdf.set_font(FONT, "B", 8.5)
            pdf.cell(0, 5, latin(f"{r['carrier']}: what it leaves out"), new_x="LMARGIN", new_y="NEXT")
            pdf.set_font(FONT, "", 8.5)
            for e in r["exclusions"]:
                meaning = notes.get(e)
                pdf.multi_cell(0, 4.5, latin(f"- {e}" + (f": {meaning}" if meaning else "")), new_x="LMARGIN", new_y="NEXT")
    else:
        pdf.set_font(FONT, "", 9)
        pdf.cell(0, 5, "No carrier has quoted yet.", new_x="LMARGIN", new_y="NEXT")

    rec = memo.get("recommendation") or {}
    if rec and (rec.get("carrier_name") or rec.get("carrier")):
        pdf.section(f"Our recommendation: {rec.get('carrier_name') or rec.get('carrier')}")
        pdf.set_font(FONT, "", 9)
        # "Check first: ..." reasons are cautions for the broker, not for the client.
        for reason in [r for r in rec.get("reasons") or [] if not r.lower().startswith("check first")]:
            pdf.multi_cell(0, 4.5, latin(f"- {reason}"), new_x="LMARGIN", new_y="NEXT")

    if memo.get("note"):
        pdf.section("A note from your broker")
        pdf.set_font(FONT, "", 9)
        pdf.multi_cell(0, 4.5, latin(memo["note"]), new_x="LMARGIN", new_y="NEXT")

    gaps = coverage_gaps(memo)
    pdf.section("Coverage worth a conversation")
    pdf.set_font(FONT, "", 9)
    if gaps:
        # The title is what the client needs; the detail is the broker's to-do.
        for f in gaps:
            pdf.multi_cell(0, 4.5, latin(f"- {f.get('title', '')}"), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(1)
        pdf.multi_cell(0, 4.5, latin("Your broker can quote any of these separately."), new_x="LMARGIN", new_y="NEXT")
    else:
        pdf.cell(0, 5, "None found in what you told us.", new_x="LMARGIN", new_y="NEXT")

    pdf.section("Next steps")
    pdf.set_font(FONT, "", 9)
    steps = list(NEXT_STEPS)
    for r in quoted:
        if r["slug"] in expiring:
            steps.insert(1, f"Your broker asks {r['carrier']} to extend its quote past {us_date(state.answers.get('effective_date', ''))}.")
    for i, step in enumerate(steps, 1):
        pdf.multi_cell(0, 4.5, latin(f"{i}. {step}"), new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())
