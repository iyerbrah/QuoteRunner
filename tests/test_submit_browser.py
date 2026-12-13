"""The submission agent's loop on the real (fictional) portals, hazards on.

Pages are fetched over HTTP in-process (HttpDriver); the same loop drives
Chromium in production (PlaywrightDriver, exercised by evals/check.py in CI).
The LLM is faked with the reference mapping.
"""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config, db, llm, main
from app.agent import submit, submit_browser
from app.agent.submit_browser import HttpDriver, submit_all, submit_to_carrier
from app.carriers import CARRIERS
from fakes import FakeLLM

COMMON = {"fein": "12-3456789", "mailing_address": "1 Main St, Houston, TX 77002", "effective_date": "2027-02-01",
          "limit_per_occurrence": 1_000_000, "limit_aggregate": 2_000_000, "deductible": 1000,
          "total_incurred_3yr": 0, "open_claims": 0}
ROOFER = {**COMMON, "description": "roofing crew", "industry_category": "roofing", "state": "TX",
          "num_employees": 8, "annual_revenue_usd": 900_000, "num_vehicles": 3, "prior_claims_3yr": 0,
          "years_in_business": 6, "business_name": "Bayou City Roofing", "roof_max_height_ft": 45,
          "roofing_work_type": "both", "uses_torch_down": True, "uses_subcontractors": True, "subcontracted_pct": 30}
CAFE = {**COMMON, "description": "Mexican restaurant", "industry_category": "restaurant", "state": "TX",
        "num_employees": 22, "annual_revenue_usd": 1_800_000, "num_vehicles": 0, "prior_claims_3yr": 1,
        "years_in_business": 11, "business_name": "Rosa's Cantina", "seating_capacity": 90, "serves_alcohol": True,
        "alcohol_sales_pct": 20, "has_deep_fryers": True, "offers_delivery": False}


@pytest.fixture(autouse=True)
def wiring(monkeypatch):
    fake = FakeLLM()
    monkeypatch.setattr(llm, "chat", fake)
    monkeypatch.setattr("app.routes.portals.time.sleep", lambda s: None)   # Lakeside's slow page
    return fake


def driver():
    return HttpDriver(TestClient(main.app))


def by_carrier(results):
    return {r.carrier: r for r in results}


def everything(answers, retry_max=None):
    return by_carrier(submit_all(list(CARRIERS), answers, driver, retry_deductible_max=retry_max))


def test_a_roofer_across_all_five_portals():
    r = everything(ROOFER, retry_max=5000)
    assert r["granite"].status == "declined" and "40 ft" in r["granite"].reason
    assert r["harborline"].status == "quoted" and r["harborline"].premium > 0
    assert r["harborline"].limit_per_occurrence == 1_000_000 and r["harborline"].expires_on
    assert r["lakeside"].status == "not_offered" and r["prairie"].status == "not_offered"
    # Ridgeline declines torch-down at a $1,000 deductible, names $2,500, and the broker approved up to $5,000.
    assert r["ridgeline"].status == "quoted" and r["ridgeline"].deductible == 2500
    assert "$2,500" in r["ridgeline"].retried and "$5,000" in r["ridgeline"].retried


def test_the_agent_gets_past_each_portals_problems():
    r = everything(ROOFER)
    assert any("Signed in again" in x for x in r["granite"].recovered)          # session expired after page 1
    assert any("503" in x for x in r["harborline"].recovered)                    # flaky rating page


def test_no_retry_beyond_what_the_broker_approved():
    r = everything(ROOFER, retry_max=2000)
    assert r["ridgeline"].status == "declined" and "2,500" in r["ridgeline"].condition
    assert r["ridgeline"].retried == ""
    assert by_carrier(submit_all(["ridgeline"], ROOFER, driver))["ridgeline"].status == "declined"


def test_values_are_written_in_each_forms_own_units_and_formats():
    r = everything(CAFE)
    assert r["granite"].sent["gross_sales_thousands"] == "1800"        # Granite asks in thousands
    assert r["lakeside"].sent["revenue"] == "1800000"                  # Lakeside in dollars
    assert r["granite"].sent["policy_effective"] == "02/01/2027"       # a text box that says MM/DD/YYYY
    assert r["lakeside"].sent["start_date"] == "2027-02-01"            # a native date picker
    assert r["granite"].status == r["lakeside"].status == r["harborline"].status == "quoted"


def test_quotes_come_back_cheapest_first():
    results = submit_all(list(CARRIERS), CAFE, driver)
    premiums = [r.premium for r in results if r.status == "quoted"]
    assert len(premiums) >= 2 and premiums == sorted(premiums)


def test_every_value_sent_comes_from_the_application():
    for r in submit_all(list(CARRIERS), ROOFER, driver, retry_deductible_max=5000):
        for portal_field in r.sent:
            assert r.sources[portal_field] in ROOFER, (r.carrier, portal_field)


def test_a_missing_required_fact_means_needs_info_and_nothing_is_submitted():
    answers = {k: v for k, v in CAFE.items() if k != "annual_revenue_usd"}
    r = everything(answers)
    assert r["granite"].status == "needs_info" and "Annual revenue" in r["granite"].missing
    assert r["granite"].missing_fields == ["annual_revenue_usd"]
    with Session(db.get_engine()) as s:
        assert s.exec(select(db.PortalSubmission).where(db.PortalSubmission.carrier == "granite")).all() == []


def test_a_rejected_format_is_fixed_once_without_changing_the_value(monkeypatch):
    monkeypatch.setattr(submit_browser, "date_format", lambda field: "%m/%d/%Y")
    monkeypatch.setattr(submit, "date_format", lambda field: "%m/%d/%Y")   # wrong for Lakeside's date picker
    r = submit_to_carrier("lakeside", CAFE, driver())
    assert r.status == "quoted" and r.sent["start_date"] == "2027-02-01"


def test_a_rejected_value_is_never_changed(monkeypatch):
    bad = {**CAFE, "fein": "123"}     # Granite checks the FEIN format; the agent must not "fix" a value
    r = submit_to_carrier("granite", bad, driver())
    assert r.status == "error"


def test_mappings_are_learned_once_per_page_then_cached(wiring):
    submit_all(["lakeside"], CAFE, driver)
    calls = len(wiring.calls)
    assert calls == 3 * submit.MAPPING_SAMPLES                # 3 pages
    submit_all(["lakeside"], CAFE, driver)
    assert len(wiring.calls) == calls


def test_a_broken_portal_does_not_stop_the_others(monkeypatch):
    real = submit_browser.read_form
    monkeypatch.setattr(submit_browser, "read_form", lambda html: 1 / 0 if "Granite" in html else real(html))
    r = everything(CAFE)
    assert r["granite"].status == "error" and r["lakeside"].status == "quoted"


def test_each_step_is_logged_for_ops():
    submit_all(["harborline"], CAFE, driver)
    with Session(db.get_engine()) as s:
        steps = [p.step for p in s.exec(select(db.PortalStep)).all()]
    assert steps[0] == "login" and "503" in steps and steps[-1] == "submit"
