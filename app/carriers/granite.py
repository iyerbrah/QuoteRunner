"""Granite Mutual: a standard-market carrier. Cheap, picky."""

from app.carriers.base import (DATE_US, FEIN, STATE_CODES, STATE_FACTORS, AppetiteRule, Carrier, Decision, Page,
                               PortalField, capped, deductible_factor, limit_factor, premium, yes_no)

CLASSES = ["Roofing contractor", "Restaurant", "Child day care center", "Other small business"]
RATES = {"Roofing contractor": 9.5, "Restaurant": 4.2, "Child day care center": 5.0, "Other small business": 2.4}
ROOFING = ("business_class", ["Roofing contractor"])
EXCLUSIONS = {"Roofing contractor": ["Exterior insulation and finish systems (EIFS)"],
              "Restaurant": ["Liquor liability"],
              "Child day care center": ["Abuse and molestation (sublimit $100,000)"]}

FIELDS = [
    PortalField(page=1, name="insured_name", label="Named insured", required=True),
    PortalField(page=1, name="fein", label="FEIN", hint="Format 12-3456789", pattern=FEIN,
                pattern_error="Enter the FEIN as 12-3456789."),
    PortalField(page=1, name="mailing_address", label="Mailing address", required=True),
    PortalField(page=1, name="risk_state", label="State of operations", type="select", options=STATE_CODES,
                required=True),
    PortalField(page=1, name="business_class", label="Business class", type="select", options=CLASSES,
                required=True),
    PortalField(page=1, name="yrs_in_business", label="Years in business", type="number", required=True),
    PortalField(page=2, name="full_time_employees", label="Number of employees", type="number", required=True),
    PortalField(page=2, name="gross_sales_thousands", label="Annual gross sales", type="number", required=True,
                hint="In thousands of US dollars: enter 1250 for $1,250,000"),
    PortalField(page=2, name="owned_autos", label="Owned autos", type="number"),
    PortalField(page=2, name="max_height_ft", label="Maximum working height (feet)", type="number",
                required=True, show_if=ROOFING),
    yes_no("hot_work", "Torch-down or other hot work?", page=2, required=True, show_if=ROOFING),
    PortalField(page=3, name="policy_effective", label="Proposed effective date", type="date", required=True,
                hint="MM/DD/YYYY", pattern=DATE_US, pattern_error="Use MM/DD/YYYY."),
    PortalField(page=3, name="occurrence_limit", label="Each occurrence limit", type="money", required=True),
    PortalField(page=3, name="aggregate_limit", label="General aggregate limit", type="money", required=True),
    PortalField(page=3, name="deductible", label="Deductible", type="select",
                options=["500", "1000", "2500", "5000"], required=True),
    PortalField(page=3, name="losses_3yr", label="Losses in the past 3 years", type="number", required=True),
    PortalField(page=3, name="incurred_3yr", label="Total incurred on those losses", type="money"),
]

APPETITE = [
    AppetiteRule(text="We don't write risks in California or New York.", field="state", op="not_in",
                 value=["CA", "NY"]),
    AppetiteRule(text="Roofers: working heights up to 40 ft.", field="roof_max_height_ft", op="<=", value=40,
                 when={"industry_category": ["roofing"]}),
    AppetiteRule(text="No torch-down or other hot work.", field="uses_torch_down", op="is", value=False,
                 when={"industry_category": ["roofing"]}),
    AppetiteRule(text="At most 1 loss in the past 3 years.", field="prior_claims_3yr", op="<=", value=1),
    AppetiteRule(text="In business 2 years or more.", field="years_in_business", op=">=", value=2),
]


def decide(d: dict) -> Decision:
    roofing = d["business_class"] == "Roofing contractor"
    if d["risk_state"] in ("CA", "NY"):
        return Decision(status="declined", reason="We don't write risks in California or New York.")
    if roofing and d.get("max_height_ft", 0) > 40:
        return Decision(status="declined", reason="Working heights above 40 ft are outside our appetite.")
    if roofing and d.get("hot_work") == "yes":
        return Decision(status="declined", reason="We don't write torch-down or other hot work.")
    if d["losses_3yr"] > 1:
        return Decision(status="declined", reason="More than 1 loss in 3 years is outside our appetite.")
    if d["yrs_in_business"] < 2:
        return Decision(status="declined", reason="We need at least 2 years in business.")
    # Not in the published guide: underwriters also look at how big the losses were.
    if d.get("incurred_3yr", 0) > 50_000:
        return Decision(status="declined", reason="Losses incurred above $50,000 in 3 years.")
    occ, agg, notes = capped(d["occurrence_limit"], d["aggregate_limit"], 2_000_000, 4_000_000)
    deductible = int(d["deductible"])
    factors = STATE_FACTORS.get(d["risk_state"], 1.0) * limit_factor(occ) * deductible_factor(deductible)
    return Decision(status="quoted", premium=premium(d["gross_sales_thousands"] * 1000, RATES[d["business_class"]],
                                                     factors, 85, d["full_time_employees"], 750),
                    limit_per_occurrence=occ, limit_aggregate=agg, deductible=deductible,
                    exclusions=EXCLUSIONS.get(d["business_class"], []), notes=notes)


CARRIER = Carrier(
    slug="granite", name="Granite Mutual", kind="Standard commercial lines", color="#3b4a6b", prefix="GM",
    pages=[Page(number=1, title="Applicant"), Page(number=2, title="Exposures"),
           Page(number=3, title="Coverage and loss history")],
    fields=FIELDS, appetite=APPETITE, decide_fn=decide,
    appetite_summary="Standard market for clean, established main-street risks and low-height roofers.",
    # The login session ends after the first page, once per login: the agent has to log in again.
    hazards={"session_expires_after_page": 1},
)
