"""Appetite matching: plain rules over the carriers' published guides."""

from app.agent.appetite import default_selection, match
from evals.appetite_eval import run

ROOFER = {"industry_category": "roofing", "state": "TX", "roof_max_height_ft": 30, "uses_torch_down": False,
          "prior_claims_3yr": 0, "years_in_business": 5, "annual_revenue_usd": 900_000, "uses_subcontractors": False}


def decisions(answers):
    return {m.carrier: m.decision for m in match(answers)}


def test_a_clean_low_roofer_goes_to_the_roofing_markets():
    assert decisions(ROOFER) == {"granite": "send", "harborline": "send", "lakeside": "skip",
                                 "ridgeline": "send", "prairie": "skip", "bramblecote": "skip"}


def test_a_skip_says_which_rule_and_which_fact():
    granite = next(m for m in match({**ROOFER, "roof_max_height_ft": 45}) if m.carrier == "granite")
    assert granite.decision == "skip"
    assert "40 ft" in granite.reasons[0] and "45" in granite.reasons[0]


def test_a_missing_fact_makes_it_unsure_not_skip():
    answers = {k: v for k, v in ROOFER.items() if k != "years_in_business"}
    granite = next(m for m in match(answers) if m.carrier == "granite")
    assert granite.decision == "unsure" and "not known" in granite.reasons[0]


def test_rules_for_other_industries_do_not_apply():
    restaurant = {"industry_category": "restaurant", "state": "KS", "serves_alcohol": False, "prior_claims_3yr": 0,
                  "years_in_business": 5, "annual_revenue_usd": 900_000}
    assert decisions(restaurant)["prairie"] == "send"      # the alcohol rule only applies if it serves alcohol


def test_an_industry_the_guide_cannot_judge_is_unsure():
    other = {"industry_category": "other", "state": "KS", "prior_claims_3yr": 0, "years_in_business": 5,
             "annual_revenue_usd": 900_000}
    assert decisions(other)["lakeside"] == "unsure"


def test_the_broker_starts_from_the_send_list():
    assert default_selection(match(ROOFER)) == ["granite", "harborline", "ridgeline"]


def test_e4_a_skip_never_loses_a_quote():
    summary = run(50)["summary"]
    assert summary["skipped_but_quoted"] == 0 and summary["invalid"] == 0
    assert summary["hit_ratio_send_only"] > summary["hit_ratio_send_all"]


def test_the_unseen_carrier_takes_restaurants_and_skips_roofers():
    restaurant = {"industry_category": "restaurant", "state": "OH", "prior_claims_3yr": 1,
                  "annual_revenue_usd": 1_800_000}
    assert decisions(restaurant)["bramblecote"] == "send"
    assert decisions({**restaurant, "state": "NY"})["bramblecote"] == "skip"
