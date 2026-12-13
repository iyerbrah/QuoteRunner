"""Ridgeline Contractors: a roofing specialist. Writes heights and hot work, with conditions."""

from app.carriers.base import (DATE_US, FEIN, STATE_CODES, STATE_FACTORS, AppetiteRule, Carrier, Decision, Page,
                               PortalField, capped, deductible_factor, limit_factor, premium, yes_no)

TRADES = ["Residential roofing", "Commercial roofing", "Residential & commercial roofing"]
RATES = {"Residential roofing": 10.5, "Commercial roofing": 8.0, "Residential & commercial roofing": 9.5}
HAZARD_DEDUCTIBLE = 2500

FIELDS = [
    PortalField(page=1, name="firm_name", label="Firm name", required=True),
    PortalField(page=1, name="fein", label="Federal employer ID", required=True, hint="12-3456789",
                pattern=FEIN, pattern_error="Federal employer ID must look like 12-3456789."),
    PortalField(page=1, name="state", label="Home state", type="select", options=STATE_CODES, required=True),
    PortalField(page=1, name="trade", label="Trade", type="select", options=TRADES, required=True),
    PortalField(page=1, name="years_experience", label="Years in business", type="number", required=True),
    PortalField(page=2, name="crew_size", label="Crew size (all employees)", type="number", required=True),
    PortalField(page=2, name="receipts", label="Gross receipts", type="money", required=True,
                hint="Last 12 months, in dollars"),
    PortalField(page=2, name="max_roof_height", label="Highest roof worked on (ft)", type="number", required=True),
    yes_no("torch_applied", "Torch-applied membranes?", page=2, required=True),
    yes_no("subs_used", "Do you use subcontractors?", page=2, required=True),
    PortalField(page=2, name="subs_pct", label="Share of work subcontracted (%)", type="number", required=True,
                show_if=("subs_used", ["yes"])),
    PortalField(page=3, name="effective", label="Effective date", type="date", required=True, hint="MM/DD/YYYY",
                pattern=DATE_US, pattern_error="Enter the date as MM/DD/YYYY."),
    PortalField(page=3, name="occ", label="Per occurrence", type="money", required=True),
    PortalField(page=3, name="agg", label="Aggregate", type="money", required=True),
    PortalField(page=3, name="ded", label="Deductible", type="money", required=True),
    PortalField(page=3, name="claims_3yr", label="Claims, last 3 years", type="number", required=True),
    PortalField(page=3, name="open_claims", label="Open claims", type="number", required=True),
]

APPETITE = [
    AppetiteRule(text="Roofing contractors only.", field="industry_category", op="in", value=["roofing"]),
    AppetiteRule(text="Roofs up to 75 ft.", field="roof_max_height_ft", op="<=", value=75),
    AppetiteRule(text="Subcontracting up to 50% of the work.", field="subcontracted_pct", op="<=", value=50,
                 when={"uses_subcontractors": [True]}),
    AppetiteRule(text="Up to 3 claims in the past 3 years.", field="prior_claims_3yr", op="<=", value=3),
]


def decide(d: dict) -> Decision:
    if d["max_roof_height"] > 75:
        return Decision(status="declined", reason="Roofs above 75 ft.")
    if d.get("subs_used") == "yes" and d.get("subs_pct", 0) > 50:
        return Decision(status="declined", reason="More than half the work subcontracted.")
    if d["claims_3yr"] > 3:
        return Decision(status="declined", reason="More than 3 claims in 3 years.")
    # Not in the published guide:
    if d["open_claims"] > 1:
        return Decision(status="declined", reason="More than 1 open claim.")
    hazardous = d["torch_applied"] == "yes" or d["max_roof_height"] > 40
    if hazardous and d["ded"] < HAZARD_DEDUCTIBLE:
        return Decision(status="declined",
                        reason=f"Hot work or heights above 40 ft need a deductible of at least ${HAZARD_DEDUCTIBLE:,}.",
                        condition={"field": "deductible", "min": HAZARD_DEDUCTIBLE})
    occ, agg, notes = capped(d["occ"], d["agg"], 2_000_000, 4_000_000)
    factors = (STATE_FACTORS.get(d["state"], 1.0) * limit_factor(occ) * deductible_factor(d["ded"])
               * (1 + 0.1 * d["claims_3yr"]) * (1.2 if hazardous else 1.0))
    exclusions = ["Residential tract housing (more than 25 units)"]
    if d["torch_applied"] == "yes":
        exclusions.append("Hot work without a fire extinguisher on the roof")
    return Decision(status="quoted", premium=premium(d["receipts"], RATES[d["trade"]], factors, 95,
                                                     d["crew_size"], 1200),
                    limit_per_occurrence=occ, limit_aggregate=agg, deductible=d["ded"],
                    exclusions=exclusions, notes=notes)


CARRIER = Carrier(
    slug="ridgeline", name="Ridgeline Contractors", kind="Roofing contractors specialist", color="#5a4a1f",
    prefix="RC", pages=[Page(number=1, title="Contractor"), Page(number=2, title="Operations"),
                        Page(number=3, title="Coverage and claims")],
    fields=FIELDS, appetite=APPETITE, decide_fn=decide,
    appetite_summary="Roofers only, residential and commercial, up to 75 ft, hot work with conditions.",
    # Money fields reject anything but digits and commas, checked as you type.
    hazards={"strict_money": True},
)
