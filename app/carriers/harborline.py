"""Harborline Specialty: an excess & surplus (E&S) carrier. Takes hard risks, charges for them."""

from app.carriers.base import (DATE_US, STATE_CODE, AppetiteRule, Carrier, Decision, Page, PortalField, capped,
                               deductible_factor, limit_factor, premium, yes_no)
from app.agent.schema import US_STATES

CLASSES = ["R-100 Roofing", "F-210 Restaurant / bar", "C-330 Childcare", "G-900 General small business"]
RATES = {"R-100 Roofing": 14.0, "F-210 Restaurant / bar": 6.5, "C-330 Childcare": 7.5,
         "G-900 General small business": 3.5}
ROOFING = ("class_code", ["R-100 Roofing"])
MIN_DEDUCTIBLE = 1000

FIELDS = [
    PortalField(page=1, name="applicant_legal_name", label="Applicant legal name", required=True),
    PortalField(page=1, name="location_state", label="Location state", required=True,
                hint="Two-letter code, e.g. TX", pattern=STATE_CODE, pattern_error="Use the two-letter code, e.g. TX."),
    PortalField(page=1, name="operations", label="Description of operations", required=True),
    PortalField(page=1, name="class_code", label="Class code", type="select", options=CLASSES, required=True),
    PortalField(page=1, name="effective_date", label="Effective date", type="date", required=True,
                hint="MM/DD/YYYY", pattern=DATE_US, pattern_error="Effective date must be MM/DD/YYYY."),
    PortalField(page=2, name="annual_revenue", label="Annual revenue (USD)", type="money", required=True),
    PortalField(page=2, name="headcount", label="Headcount", type="number", required=True),
    PortalField(page=2, name="prior_claims", label="Claims in the last 3 years", type="number", required=True),
    PortalField(page=2, name="total_incurred", label="Total incurred, last 3 years (USD)", type="money"),
    PortalField(page=2, name="open_claims", label="Open claims", type="number"),
    PortalField(page=2, name="roof_height_ft", label="Roof height (ft)", type="number", required=True,
                show_if=ROOFING),
    yes_no("torch_down", "Torch-down work", page=2, required=True, show_if=ROOFING),
    PortalField(page=2, name="subcontracted_percent", label="Work subcontracted (%)", type="number",
                show_if=ROOFING),
    PortalField(page=2, name="liquor_percent", label="Liquor share of sales (%)", type="number",
                show_if=("class_code", ["F-210 Restaurant / bar"])),
    PortalField(page=3, name="each_occurrence", label="Each occurrence", type="money", required=True),
    PortalField(page=3, name="general_aggregate", label="General aggregate", type="money", required=True),
    PortalField(page=3, name="deductible", label="Deductible (USD)", type="money", required=True),
]

APPETITE = [
    AppetiteRule(text="All classes, all 50 states.", field="state", op="in", value=list(US_STATES)),
    AppetiteRule(text="Up to 5 claims in the past 3 years.", field="prior_claims_3yr", op="<=", value=5),
    AppetiteRule(text="Annual revenue up to $20,000,000.", field="annual_revenue_usd", op="<=", value=20_000_000),
]


def decide(d: dict) -> Decision:
    if d["prior_claims"] > 5:
        return Decision(status="declined", reason="More than 5 claims in 3 years.")
    if d["annual_revenue"] > 20_000_000:
        return Decision(status="declined", reason="Revenue above $20,000,000.")
    if d["location_state"] not in US_STATES:
        return Decision(status="declined", reason="We only write risks located in the United States.")
    # Not in the published guide: E&S business carries a minimum deductible.
    if d["deductible"] < MIN_DEDUCTIBLE:
        return Decision(status="declined", reason=f"Our minimum deductible is ${MIN_DEDUCTIBLE:,}.",
                        condition={"field": "deductible", "min": MIN_DEDUCTIBLE})
    roofing = d["class_code"] == "R-100 Roofing"
    factors = 1 + 0.15 * d["prior_claims"]
    exclusions = ["Assault and battery"] if d["class_code"] == "F-210 Restaurant / bar" else []
    if roofing and d.get("roof_height_ft", 0) > 40:
        factors *= 1.35
        exclusions.append("Work above 3 stories")
    if roofing and d.get("torch_down") == "yes":
        factors *= 1.25
        exclusions.append("Hot work without a written fire-watch program")
    if (d.get("liquor_percent") or 0) > 50:
        factors *= 1.4
    max_occ, max_agg = (1_000_000, 2_000_000) if roofing else (2_000_000, 4_000_000)
    occ, agg, notes = capped(d["each_occurrence"], d["general_aggregate"], max_occ, max_agg)
    factors *= limit_factor(occ) * deductible_factor(d["deductible"])
    return Decision(status="quoted", premium=premium(d["annual_revenue"], RATES[d["class_code"]], factors, 110,
                                                     d["headcount"], 1500),
                    limit_per_occurrence=occ, limit_aggregate=agg, deductible=d["deductible"],
                    exclusions=exclusions, notes=notes)


CARRIER = Carrier(
    slug="harborline", name="Harborline Specialty", kind="Excess & surplus lines", color="#7a2e3b", prefix="HS",
    pages=[Page(number=1, title="Risk"), Page(number=2, title="Rating"), Page(number=3, title="Coverage")],
    fields=FIELDS, appetite=APPETITE, decide_fn=decide,
    appetite_summary="E&S market for hard-to-place risks: heights, hot work, losses, liquor. Priced to match.",
    # The rating page fails with a 503 the first time it's submitted in a session.
    hazards={"flaky_page": 2},
)
