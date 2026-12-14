"""
Bramblecote Mutual: a FICTIONAL regional mutual, and the portal the agent has never seen.

The other five carriers share one portal template, so the agent's page reader knows
their conventions. Bramblecote's portal (app/routes/unseen_portal.py, templates in
app/templates/unseen/) is built differently on purpose: its own URLs, a "Producer ID"
and "Access code" sign-in, an eligibility gate with radio buttons, carrier jargon for
labels ("Gross receipts (prior 12 mo.)", "Loss count, 36 mo."), a review page whose
box says "Bind request? No, indication only", and an indication page that calls the
premium "Indicated annual cost" in a table. The agent gets through it with the
bounded model fallback (app/agent/fallback.py), never with code written for it.

The fields below are only the "risk details" page; the gate and review steps are the
portal's own and carry no facts about the business.
"""

from app.carriers.base import (DATE_US, STATE_CODE, STATE_FACTORS, AppetiteRule, Carrier, Decision, Page,
                               PortalField, capped, deductible_factor, limit_factor, premium)

EATING = "5812 Eating places"
GENERAL = "8999 General commercial, NOC"
CLASSES = [EATING, GENERAL]
RATES = {EATING: 5.2, GENERAL: 2.4}
NOT_WRITTEN = ["NY", "FL", "LA"]
MAX_LOSSES = 3
MAX_RECEIPTS = 5_000_000
MAX_LIQUOR_PCT = 40           # private: not in the published guide
MIN_YEARS = 2                 # private

FIELDS = [
    PortalField(name="insd_nm", label="Named insured", required=True),
    PortalField(name="cob", label="Class of business", type="select", options=CLASSES, required=True),
    PortalField(name="risk_st", label="Risk state (postal code)", required=True, pattern=STATE_CODE,
                pattern_error="Risk state: two capital letters, e.g. OH."),
    PortalField(name="prop_eff", label="Proposed effective", type="date", required=True, hint="MM/DD/YYYY",
                pattern=DATE_US, pattern_error="Proposed effective: MM/DD/YYYY."),
    PortalField(name="gross_rcpts", label="Gross receipts (prior 12 mo.)", type="money", required=True,
                hint="US dollars, whole"),
    PortalField(name="fte", label="Full-time equivalents", type="number", required=True),
    PortalField(name="yrs_cur_own", label="Years under current ownership", type="number", required=True),
    PortalField(name="loss_ct_36", label="Loss count, 36 mo.", type="number", required=True,
                hint="Number of claims, not dollars"),
    PortalField(name="liq_pct", label="Liquor receipts, % of gross", type="number",
                hint="Leave blank if none"),
    PortalField(name="occ_lmt", label="Per-occurrence limit sought", type="money", required=True,
                hint="US dollars"),
    PortalField(name="agg_lmt", label="Aggregate limit sought", type="money", required=True, hint="US dollars"),
    PortalField(name="ded", label="Deductible, per claim", type="money", required=True, hint="US dollars"),
]

APPETITE = [
    AppetiteRule(text="Eating places and general commercial risks only; no contractors or childcare.",
                 field="industry_category", op="in", value=["restaurant", "other"]),
    AppetiteRule(text="Not written in New York, Florida or Louisiana.", field="state", op="not_in",
                 value=NOT_WRITTEN),
    AppetiteRule(text=f"No more than {MAX_LOSSES} losses in the past 36 months.", field="prior_claims_3yr",
                 op="<=", value=MAX_LOSSES),
    AppetiteRule(text="Gross receipts up to $5,000,000.", field="annual_revenue_usd", op="<=",
                 value=MAX_RECEIPTS),
]


def decide(d: dict) -> Decision:
    if d["cob"] not in CLASSES:
        return Decision(status="declined", reason="Class of business not eligible.")
    if d["risk_st"] in NOT_WRITTEN:
        return Decision(status="declined", reason=f"Not written in {d['risk_st']}.")
    if d["loss_ct_36"] > MAX_LOSSES:
        return Decision(status="declined", reason=f"More than {MAX_LOSSES} losses in 36 months.")
    if d["gross_rcpts"] > MAX_RECEIPTS:
        return Decision(status="declined", reason="Gross receipts above $5,000,000.")
    # Private rules, stricter than the guide.
    if (d.get("liq_pct") or 0) > MAX_LIQUOR_PCT:
        return Decision(status="declined", reason="Liquor receipts above 40% of gross: refer to a bar program.")
    if d["yrs_cur_own"] < MIN_YEARS:
        return Decision(status="declined", reason="Under 2 years of current ownership: underwriter review needed.")
    occ, agg, notes = capped(d["occ_lmt"], d["agg_lmt"], 1_000_000, 2_000_000)
    factors = ((1 + 0.12 * d["loss_ct_36"]) * STATE_FACTORS.get(d["risk_st"], 1.0)
               * limit_factor(occ) * deductible_factor(d["ded"]))
    exclusions = ["Liquor liability"] if d["cob"] == EATING and (d.get("liq_pct") or 0) > 0 else []
    return Decision(status="quoted", premium=premium(d["gross_rcpts"], RATES[d["cob"]], factors, 60, d["fte"], 1100),
                    limit_per_occurrence=occ, limit_aggregate=agg, deductible=d["ded"], exclusions=exclusions,
                    notes=notes)


CARRIER = Carrier(
    slug="bramblecote", name="Bramblecote Mutual", kind="Regional mutual", color="#4a5d23", prefix="BMI",
    pages=[Page(number=1, title="Risk details")],
    fields=FIELDS, appetite=APPETITE, decide_fn=decide,
    appetite_summary="Regional mutual for eating places and general commercial risks with clean loss records.",
)
