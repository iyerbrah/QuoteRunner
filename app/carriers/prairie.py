"""Prairie Mutual: a regional BOP writer in eleven central states. No roofers, no daycares."""

from app.carriers.base import (DATE_US, AppetiteRule, Carrier, Decision, Page, PortalField, capped,
                               deductible_factor, limit_factor, premium, yes_no)

STATES = ["AR", "CO", "IA", "KS", "MO", "ND", "NE", "NM", "OK", "SD", "TX"]
CATEGORIES = ["Restaurant", "Retail", "Office", "Service business"]
RATES = {"Restaurant": 3.2, "Retail": 1.9, "Office": 1.4, "Service business": 2.2}
RESTAURANT = ("category", ["Restaurant"])

FIELDS = [
    PortalField(page=1, name="insured", label="Insured name", required=True),
    PortalField(page=1, name="physical_state", label="Physical location state", type="select", options=STATES,
                required=True, hint="We write these eleven states only"),
    PortalField(page=1, name="category", label="Category", type="select", options=CATEGORIES, required=True),
    PortalField(page=1, name="years", label="Years under current ownership or longer", type="number", required=True),
    PortalField(page=2, name="annual_sales", label="Annual sales ($000s)", type="number", required=True,
                hint="Thousands of dollars"),
    PortalField(page=2, name="staff", label="Staff", type="number", required=True),
    PortalField(page=2, name="vehicles", label="Business vehicles", type="number"),
    PortalField(page=2, name="seating", label="Seating", type="number", required=True, show_if=RESTAURANT),
    PortalField(page=2, name="liquor_pct", label="Liquor % of sales", type="number", show_if=RESTAURANT,
                hint="Leave empty if you don't serve alcohol"),
    yes_no("fryers", "Deep fat fryers?", page=2, required=True, show_if=RESTAURANT),
    PortalField(page=3, name="claims", label="Claims (3 yrs)", type="number", required=True),
    PortalField(page=3, name="incurred", label="Incurred losses (3 yrs, $)", type="money"),
    PortalField(page=3, name="eff_date", label="Effective", type="date", required=True, hint="MM/DD/YYYY",
                pattern=DATE_US, pattern_error="Use MM/DD/YYYY."),
    PortalField(page=3, name="occ_limit", label="Occurrence limit", type="money", required=True),
    PortalField(page=3, name="agg_limit", label="Aggregate limit", type="money", required=True),
    PortalField(page=3, name="deductible", label="Deductible", type="select", options=["500", "1000", "2500"],
                required=True),
]

APPETITE = [
    AppetiteRule(text="Arkansas, Colorado, Iowa, Kansas, Missouri, North and South Dakota, Nebraska, "
                      "New Mexico, Oklahoma and Texas only.", field="state", op="in", value=STATES),
    AppetiteRule(text="Restaurants, retail, offices and service businesses. No roofers, no daycares.",
                 field="industry_category", op="in", value=["restaurant"], unsure_values=["other"]),
    AppetiteRule(text="3 years in business or more.", field="years_in_business", op=">=", value=3),
    AppetiteRule(text="At most 1 claim in the past 3 years.", field="prior_claims_3yr", op="<=", value=1),
    AppetiteRule(text="Annual sales up to $3,000,000.", field="annual_revenue_usd", op="<=", value=3_000_000),
    AppetiteRule(text="Restaurants: liquor up to 25% of sales.", field="alcohol_sales_pct", op="<=", value=25,
                 when={"industry_category": ["restaurant"], "serves_alcohol": [True]}),
]


def decide(d: dict) -> Decision:
    if d["years"] < 3:
        return Decision(status="declined", reason="We need 3 years in business.")
    if d["claims"] > 1:
        return Decision(status="declined", reason="More than 1 claim in 3 years.")
    if d["annual_sales"] > 3_000:
        return Decision(status="declined", reason="Sales above $3,000,000.")
    if d.get("liquor_pct", 0) > 25:
        return Decision(status="declined", reason="Liquor above 25% of sales.")
    # Not in the published guide:
    if d.get("fryers") == "yes" and d.get("seating", 0) > 100:
        return Decision(status="declined", reason="Large kitchens with fryers need hood inspections we can't arrange.")
    if (d.get("incurred") or 0) > 25_000:
        return Decision(status="declined", reason="Incurred losses above $25,000.")
    occ, agg, notes = capped(d["occ_limit"], d["agg_limit"], 1_000_000, 2_000_000)
    deductible = int(d["deductible"])
    exclusions = ["Liquor liability"] if d.get("liquor_pct", 0) > 0 else []
    return Decision(status="quoted", premium=premium(d["annual_sales"] * 1000, RATES[d["category"]],
                                                     limit_factor(occ) * deductible_factor(deductible), 55,
                                                     d["staff"], 550),
                    limit_per_occurrence=occ, limit_aggregate=agg, deductible=deductible,
                    exclusions=exclusions, notes=notes)


CARRIER = Carrier(
    slug="prairie", name="Prairie Mutual", kind="Regional business owner's policies", color="#6b4f2f", prefix="PM",
    pages=[Page(number=1, title="Insured"), Page(number=2, title="Exposure"), Page(number=3, title="History and limits")],
    fields=FIELDS, appetite=APPETITE, decide_fn=decide,
    appetite_summary="Main-street package policies in eleven central states; established, clean accounts.",
    hazards={},
)
