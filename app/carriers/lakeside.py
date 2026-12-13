"""Lakeside Commercial: a main-street business owner's policy (BOP) carrier."""

from app.carriers.base import (STATE_CODES, STATE_FACTORS, AppetiteRule, Carrier, Decision, Page, PortalField,
                               capped, deductible_factor, limit_factor, premium, yes_no)

TYPES = ["Restaurant", "Daycare", "Retail store", "Office", "Other"]
RATES = {"Restaurant": 3.6, "Daycare": 4.4, "Retail store": 2.0, "Office": 1.5}
RESTAURANT = ("business_type", ["Restaurant"])
DAYCARE = ("business_type", ["Daycare"])

FIELDS = [
    PortalField(page=1, name="business_name", label="Business name", required=True),
    PortalField(page=1, name="state", label="State", type="select", options=STATE_CODES, required=True),
    PortalField(page=1, name="business_type", label="Type of business", type="select", options=TYPES,
                required=True),
    PortalField(page=1, name="years_operating", label="Years operating", type="number", required=True),
    # A native date picker: it takes YYYY-MM-DD, unlike the other portals.
    PortalField(page=1, name="start_date", label="Coverage start date", type="date", required=True),
    PortalField(page=2, name="revenue", label="Annual revenue ($)", type="money", required=True),
    PortalField(page=2, name="employees", label="Employees", type="number", required=True),
    PortalField(page=2, name="seats", label="Seats", type="number", required=True, show_if=RESTAURANT),
    PortalField(page=2, name="alcohol_percent", label="Alcohol as % of sales", type="number", show_if=RESTAURANT,
                hint="0 if you don't serve alcohol"),
    PortalField(page=2, name="children_capacity", label="Licensed capacity", type="number", required=True,
                show_if=DAYCARE),
    yes_no("swimming_pool", "Swimming pool on premises", page=2, required=True, show_if=DAYCARE),
    yes_no("transports_children", "Do you transport children?", page=2, required=True, show_if=DAYCARE),
    PortalField(page=3, name="prior_losses", label="Prior losses (3 years)", type="number", required=True),
    PortalField(page=3, name="open_claims", label="Open claims", type="number"),
    PortalField(page=3, name="occurrence_limit", label="Each occurrence limit ($)", type="money", required=True),
    PortalField(page=3, name="aggregate_limit", label="Aggregate limit ($)", type="money", required=True),
    PortalField(page=3, name="deductible", label="Property and liability deductible", type="select",
                options=["500", "1000", "2500"], required=True),
]

APPETITE = [
    AppetiteRule(text="Restaurants, daycares, retail stores and offices only.", field="industry_category",
                 op="in", value=["restaurant", "daycare"], unsure_values=["other"]),
    AppetiteRule(text="Restaurants: alcohol up to 40% of sales.", field="alcohol_sales_pct", op="<=", value=40,
                 when={"industry_category": ["restaurant"], "serves_alcohol": [True]}),
    AppetiteRule(text="Daycares: no swimming pools.", field="has_pool", op="is", value=False,
                 when={"industry_category": ["daycare"]}),
    AppetiteRule(text="At most 2 losses in the past 3 years.", field="prior_claims_3yr", op="<=", value=2),
    AppetiteRule(text="Annual revenue up to $5,000,000.", field="annual_revenue_usd", op="<=", value=5_000_000),
]


def decide(d: dict) -> Decision:
    if d["business_type"] not in RATES:
        return Decision(status="declined", reason="We only write restaurants, daycares, retail stores and offices.")
    if (d.get("alcohol_percent") or 0) > 40:
        return Decision(status="declined", reason="Alcohol above 40% of sales is outside our BOP program.")
    if d.get("swimming_pool") == "yes":
        return Decision(status="declined", reason="We don't write daycares with a pool.")
    if d["prior_losses"] > 2:
        return Decision(status="declined", reason="More than 2 losses in 3 years.")
    if d["revenue"] > 5_000_000:
        return Decision(status="declined", reason="Our BOP program is for businesses under $5M in revenue.")
    # Not in the published guide:
    if d.get("transports_children") == "yes":
        return Decision(status="declined", reason="Transporting children needs a commercial auto policy we don't write.")
    if (d.get("open_claims") or 0) > 0:
        return Decision(status="declined", reason="We don't write accounts with open claims.")
    occ, agg, notes = capped(d["occurrence_limit"], d["aggregate_limit"], 1_000_000, 2_000_000)
    deductible = int(d["deductible"])
    factors = STATE_FACTORS.get(d["state"], 1.0) * limit_factor(occ) * deductible_factor(deductible)
    exclusions = ["Liquor liability"] if (d.get("alcohol_percent") or 0) > 0 else []
    if d["business_type"] == "Daycare":
        exclusions.append("Abuse and molestation")
    return Decision(status="quoted", premium=premium(d["revenue"], RATES[d["business_type"]], factors, 60,
                                                     d["employees"], 600),
                    limit_per_occurrence=occ, limit_aggregate=agg, deductible=deductible,
                    exclusions=exclusions, notes=notes)


CARRIER = Carrier(
    slug="lakeside", name="Lakeside Commercial", kind="Business owner's policies", color="#2f6b5a", prefix="LC",
    pages=[Page(number=1, title="Business"), Page(number=2, title="Operations"),
           Page(number=3, title="Losses and coverage")],
    fields=FIELDS, appetite=APPETITE, decide_fn=decide,
    appetite_summary="Package policies for restaurants, daycares, shops and offices up to $5M revenue.",
    # The operations page is slow to load.
    hazards={"slow_page": 2, "slow_seconds": 2.0},
)
