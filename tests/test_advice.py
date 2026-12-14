"""The broker memo: plain-rule advice on one submission (no LLM anywhere)."""

from app.agent import advice
from app.agent.workflow import Claim, Source, SubmissionState, set_answer

POLICY = Source(kind="document", document_name="p.pdf", document_kind="Prior policy", page=1, quote="...")
LOSS_RUN = Source(kind="document", document_name="l.pdf", document_kind="Loss run", page=1, quote="...")

KITCHEN = {"business_name": "Golden Kitchen", "industry_category": "restaurant", "state": "MT",
           "num_employees": 9, "num_vehicles": 0, "serves_alcohol": True, "alcohol_sales_pct": 10,
           "offers_delivery": False, "effective_date": "2027-01-24", "expiring_premium": 22_140,
           "deductible": 1_000, "limit_per_occurrence": 2_000_000, "limit_aggregate": 4_000_000}
KITCHEN_CLAIMS = [("2023-10-13", "Slip and fall - customer", 31_400, "closed"),
                  ("2024-10-15", "Kitchen grease fire", 32_100, "open"),
                  ("2025-11-19", "Burn injury - customer", 43_900, "closed"),
                  ("2026-02-14", "Food illness complaint", 57_600, "open")]


def quote(carrier="granite", premium=8_880, expires_on="01/13/2027", occ=2_000_000, agg=4_000_000,
          deductible=1_000, exclusions=("Liquor liability",), status="quoted", **extra) -> dict:
    return {"carrier": carrier, "carrier_name": carrier.title(), "status": status, "premium": premium,
            "expires_on": expires_on, "limit_per_occurrence": occ, "limit_aggregate": agg,
            "deductible": deductible, "exclusions": list(exclusions), **extra}


def kitchen(*quotes, **answers) -> SubmissionState:
    state = SubmissionState()
    for field, value in {**KITCHEN, **answers}.items():
        set_answer(state, field, value, POLICY)
    state.claims = [Claim(date_of_loss=d, description=t, incurred_usd=n, status=s, source=LOSS_RUN)
                    for d, t, n, s in KITCHEN_CLAIMS]
    state.quotes = list(quotes)
    return state


def flag(memo, code, carrier=None):
    return next(f for f in memo.flags if f.code == code and (carrier is None or f.carrier == carrier))


def codes(memo):
    return {f.code for f in memo.flags}


def test_the_live_golden_kitchen_quote_is_flagged_twice():
    memo = advice.build_memo(kitchen(quote()))
    expiry = flag(memo, "quote_expires_before_effective", "granite")
    assert expiry.severity == "high"
    assert "valid until 01/13/2027, 11 days before the policy would start on 01/24/2027" in expiry.title
    cheap = flag(memo, "premium_far_below_expiring", "granite")
    assert cheap.severity == "high"
    assert "$8,880 is 60% under the expiring $22,140, with 2 open claims" in cheap.title
    assert "Prior policy p.1" in cheap.basis


def test_restaurant_coverage_gaps_and_losses():
    memo = advice.build_memo(kitchen(quote()))
    assert {"liquor_liability", "workers_comp", "open_claims", "claim_frequency", "loss_trend",
            "large_loss"} <= codes(memo)
    assert "hired_non_owned_auto" not in codes(memo)       # no delivery
    liquor = flag(memo, "liquor_liability")
    assert liquor.group == "coverage" and "excluded by Granite" in liquor.basis
    assert flag(memo, "open_claims").severity == "high"
    assert "Food illness complaint 02/14/2026 $57,600" in flag(memo, "open_claims").basis
    assert flag(memo, "claim_frequency").severity == "high"   # 3 in the 3 years before 01/24/2027


def test_fryers_and_a_grease_fire_claim_ask_about_the_hood_system():
    memo = advice.build_memo(kitchen(quote(), has_deep_fryers=True))
    fire = flag(memo, "kitchen_fire_suppression")
    assert fire.group == "coverage" and fire.severity == "high"       # a kitchen fire is on the loss run
    assert "hood suppression system" in fire.detail
    assert "Deep fryers: Yes (Prior policy p.1)" in fire.basis
    assert "10/15/2024 claim" in fire.basis and "Loss run p.1" in fire.basis


def test_fryers_alone_are_a_medium_question_and_no_fryers_no_fire_no_flag():
    no_fire = SubmissionState()
    for field, value in {**KITCHEN, "has_deep_fryers": True}.items():
        set_answer(no_fire, field, value, POLICY)
    assert flag(advice.build_memo(no_fire), "kitchen_fire_suppression").severity == "medium"

    plain = SubmissionState()
    for field, value in {**KITCHEN, "has_deep_fryers": False}.items():
        set_answer(plain, field, value, POLICY)
    assert "kitchen_fire_suppression" not in codes(advice.build_memo(plain))


def test_a_grease_fire_without_fryers_still_asks_and_other_industries_never_do():
    memo = advice.build_memo(kitchen(has_deep_fryers=False))
    assert flag(memo, "kitchen_fire_suppression").basis.startswith("10/15/2024 claim")
    roofer = kitchen(industry_category="roofing")
    assert "kitchen_fire_suppression" not in codes(advice.build_memo(roofer))


def test_kitchen_fire_reads_the_row_words():
    def claim(words):
        return Claim(date_of_loss="2024-01-01", description="", incurred_usd=1, status="closed",
                     source=Source(kind="document", document_name="l.pdf", quote=words))
    assert advice.is_kitchen_fire(claim("C-1 01/01/2024 Kitchen grease fire Open $32,100"))
    assert advice.is_kitchen_fire(claim("Fire in the fryer, smoke damage"))
    assert not advice.is_kitchen_fire(claim("Slip and fall - customer"))
    assert not advice.is_kitchen_fire(claim("Wildfire smoke closure"))


def test_third_party_delivery_still_raises_hired_and_non_owned_auto():
    memo = advice.build_memo(kitchen(offers_delivery=True, delivery_method="third-party apps"))
    hnoa = flag(memo, "hired_non_owned_auto")
    assert "third-party apps, not its own drivers" in hnoa.title
    assert "by third-party apps" in hnoa.basis


def test_contractor_daycare_and_risk_flags():
    roofer = SubmissionState(answers={"industry_category": "roofing", "roof_max_height_ft": 45,
                                      "uses_torch_down": True, "subcontracted_pct": 60})
    assert {"products_completed_ops", "roof_height", "hot_work", "subcontractor_certificates"} <= codes(
        advice.build_memo(roofer))
    daycare = SubmissionState(answers={"industry_category": "daycare", "has_pool": True,
                                       "transports_children": True},
                              quotes=[quote("lakeside", exclusions=["Abuse and molestation"])])
    memo = advice.build_memo(daycare)
    assert {"abuse_molestation", "daycare_pool", "commercial_auto"} <= codes(memo)
    assert "Lakeside" in flag(memo, "abuse_molestation").basis


def test_deductible_and_limits_checks():
    memo = advice.build_memo(kitchen(quote("prairie", premium=21_000, expires_on="03/01/2027", deductible=2_500,
                                           occ=1_000_000, agg=2_000_000, retried="Resubmitted with a $2,500 "
                                           "deductible (approved up to $5,000)")))
    assert flag(memo, "deductible_above_request").severity == "medium"
    assert "approved up to $5,000" in flag(memo, "deductible_above_request").detail
    limits = flag(memo, "limits_changed")
    assert limits.severity == "high" and "$1,000,000 / $2,000,000, not the $2,000,000 / $4,000,000" in limits.title
    assert "premium_far_below_expiring" not in codes(memo)   # $21,000 is within 30%


def test_premium_far_above_expiring():
    memo = advice.build_memo(kitchen(quote(premium=30_000, expires_on="03/01/2027")))
    assert flag(memo, "premium_far_above_expiring").severity == "medium"


def test_declines_and_errors_are_not_checked():
    memo = advice.build_memo(kitchen(quote(status="declined", premium=None)))
    assert not [f for f in memo.flags if f.group == "quote"]
    assert memo.recommendation.carrier is None
    assert memo.recommendation.reasons == ["No carrier quoted: Granite declined."]


def test_no_quotes_no_recommendation():
    memo = advice.build_memo(kitchen())
    assert memo.recommendation.carrier is None and memo.recommendation.reasons == ["No quotes yet."]


def test_recommends_the_cheapest_clean_quote_with_the_requested_limits():
    state = kitchen(quote("granite", premium=8_880),                                   # expires too early
                    quote("lakeside", premium=17_000, expires_on="03/01/2027", occ=1_000_000, agg=2_000_000),
                    quote("prairie", premium=19_500, expires_on="03/01/2027"),
                    quote("harborline", premium=24_000, expires_on="03/01/2027", exclusions=["Assault and battery"]))
    rec = advice.build_memo(state).recommendation
    assert rec.carrier == "prairie"
    assert "Requested limits $2,000,000 / $4,000,000." in rec.reasons
    assert "Quote valid past the 01/24/2027 start." in rec.reasons
    assert "Excludes: Liquor liability." in rec.reasons


def test_a_dismissed_check_no_longer_counts_against_a_quote():
    state = kitchen(quote("granite", premium=8_880), quote("prairie", premium=19_500, expires_on="03/01/2027"))
    assert advice.build_memo(state).recommendation.carrier == "prairie"
    state.advice = {"dismissed": ["quote_expires_before_effective:granite", "premium_far_below_expiring:granite",
                                  "not-a-flag"], "note": "Granite confirmed by phone.", "approved": True,
                    "approved_at": "2026-12-14T10:00:00+00:00"}
    memo = advice.build_memo(state)
    assert memo.dismissed == ["quote_expires_before_effective:granite", "premium_far_below_expiring:granite"]
    assert memo.recommendation.carrier == "granite"
    assert memo.note == "Granite confirmed by phone." and memo.approved
    assert {f.id for f in memo.active()} == {f.id for f in memo.flags} - set(memo.dismissed)


def test_exclusion_notes_explain_every_carrier_exclusion():
    # Every exclusion the five carriers return (app/carriers/*.py).
    known = ["Liquor liability", "Abuse and molestation", "Abuse and molestation (sublimit $100,000)",
             "Assault and battery", "Exterior insulation and finish systems (EIFS)",
             "Residential tract housing (more than 25 units)", "Hot work without a fire extinguisher on the roof",
             "Hot work without a written fire-watch program", "Work above 3 stories"]
    for text in known:
        assert advice.explain_exclusion(text) != advice.UNKNOWN_EXCLUSION, text
    assert "$100,000" in advice.explain_exclusion("Abuse and molestation (sublimit $100,000)")
    assert advice.explain_exclusion("Flood") == advice.UNKNOWN_EXCLUSION
    memo = advice.build_memo(kitchen(quote()))
    assert list(memo.exclusion_notes) == ["Liquor liability"]


def test_memo_json_has_flag_ids_and_coverage():
    data = advice.build_memo(kitchen(quote())).model_dump(mode="json")
    assert all("id" in f for f in data["flags"])
    assert "Liquor Liability" in [c["policy"] for c in data["coverage"]]
    assert advice.AdviceMemo.model_validate(data).flags[0].id == data["flags"][0]["id"]


def test_unreadable_quotes_are_skipped():
    memo = advice.build_memo(kitchen({"carrier": "x"}, quote()))
    assert memo.recommendation.carrier == "granite"


def test_risk_flags_say_what_they_rest_on():
    state = SubmissionState()
    for field, value in {"industry_category": "roofing", "roof_max_height_ft": 45}.items():
        set_answer(state, field, value, POLICY)
    assert flag(advice.build_memo(state), "roof_height").basis == "Tallest roof worked on (ft): 45 (Prior policy p.1)"
