"""Tests for the five fictional carriers: their rules, their forms, and their portals over HTTP."""

import json
import re

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config, db, main
from app.carriers import CARRIERS, UNSEEN, validate_form, validate_page

GRANITE = CARRIERS["granite"]
ROOFER = {"business_class": "Roofing contractor", "risk_state": "TX", "full_time_employees": 8,
          "gross_sales_thousands": 900, "losses_3yr": 0, "max_height_ft": 30, "hot_work": "no",
          "yrs_in_business": 5, "occurrence_limit": 1_000_000, "aggregate_limit": 2_000_000, "deductible": "1000"}


@pytest.fixture
def no_hazards(monkeypatch):
    monkeypatch.setattr(config, "PORTAL_HAZARDS", False)


# --- Rules ----------------------------------------------------------------------
def test_granite_quotes_with_the_published_formula():
    # 900k / 1000 x 9.5 (roofing) x 1.1 (TX) x 1.0 (1M limit) x 1.0 ($1,000 deductible) + 85 x 8 = 10,085 -> 10,080
    d = GRANITE.decide(ROOFER)
    assert (d.status, d.premium, d.limit_per_occurrence, d.deductible) == ("quoted", 10_080, 1_000_000, 1000)
    assert d.exclusions and not d.notes


@pytest.mark.parametrize("change, reason", [
    ({"max_height_ft": 45}, "40 ft"), ({"hot_work": "yes"}, "hot work"), ({"losses_3yr": 2}, "1 loss"),
    ({"risk_state": "CA"}, "California"), ({"yrs_in_business": 1}, "2 years"),
    ({"incurred_3yr": 60_000}, "$50,000"),      # private rule: not in the published guide
])
def test_granite_declines(change, reason):
    d = GRANITE.decide({**ROOFER, **change})
    assert d.status == "declined" and reason in d.reason


def test_limits_above_a_carriers_maximum_are_capped_with_a_note():
    d = GRANITE.decide({**ROOFER, "occurrence_limit": 5_000_000, "aggregate_limit": 10_000_000})
    assert (d.limit_per_occurrence, d.limit_aggregate) == (2_000_000, 4_000_000)
    assert "capped" in d.notes[0]


HARBOR = {"class_code": "R-100 Roofing", "location_state": "TX", "annual_revenue": 900_000, "headcount": 8,
          "prior_claims": 0, "roof_height_ft": 30, "torch_down": "no", "each_occurrence": 1_000_000,
          "general_aggregate": 2_000_000, "deductible": 1000}


def test_harborline_takes_hard_risks_but_charges_more():
    base = CARRIERS["harborline"].decide(HARBOR)
    risky = CARRIERS["harborline"].decide({**HARBOR, "roof_height_ft": 60, "torch_down": "yes", "prior_claims": 3})
    assert base.status == risky.status == "quoted" and risky.premium > 2 * base.premium
    assert len(risky.exclusions) == 2


def test_harborline_declines_a_low_deductible_and_says_what_would_change_it():
    d = CARRIERS["harborline"].decide({**HARBOR, "deductible": 500})
    assert d.status == "declined" and d.condition == {"field": "deductible", "min": 1000}


def test_harborline_caps_roofers_at_one_million():
    d = CARRIERS["harborline"].decide({**HARBOR, "each_occurrence": 2_000_000, "general_aggregate": 4_000_000})
    assert (d.limit_per_occurrence, d.limit_aggregate) == (1_000_000, 2_000_000)


DAYCARE = {"business_type": "Daycare", "state": "TX", "revenue": 600_000, "employees": 9, "years_operating": 4,
           "children_capacity": 40, "swimming_pool": "no", "transports_children": "no", "prior_losses": 0,
           "occurrence_limit": 1_000_000, "aggregate_limit": 2_000_000, "deductible": "1000"}


@pytest.mark.parametrize("change, status", [
    ({}, "quoted"), ({"swimming_pool": "yes"}, "declined"), ({"transports_children": "yes"}, "declined"),
    ({"open_claims": 1}, "declined"), ({"business_type": "Other"}, "declined"),
])
def test_lakeside(change, status):
    assert CARRIERS["lakeside"].decide({**DAYCARE, **change}).status == status


RIDGE = {"trade": "Residential roofing", "state": "TX", "crew_size": 8, "receipts": 900_000, "max_roof_height": 30,
         "torch_applied": "no", "subs_used": "no", "claims_3yr": 0, "open_claims": 0, "occ": 1_000_000,
         "agg": 2_000_000, "ded": 1000}


def test_ridgeline_writes_heights_only_with_a_higher_deductible():
    high = {**RIDGE, "max_roof_height": 60}
    d = CARRIERS["ridgeline"].decide(high)
    assert d.status == "declined" and d.condition == {"field": "deductible", "min": 2500}
    assert CARRIERS["ridgeline"].decide({**high, "ded": 2500}).status == "quoted"
    assert CARRIERS["ridgeline"].decide({**RIDGE, "max_roof_height": 80}).status == "declined"


PRAIRIE = {"category": "Restaurant", "physical_state": "KS", "years": 5, "annual_sales": 900, "staff": 12,
           "seating": 60, "fryers": "yes", "claims": 0, "occ_limit": 1_000_000, "agg_limit": 2_000_000,
           "deductible": "1000"}


@pytest.mark.parametrize("change, status", [
    ({}, "quoted"), ({"seating": 120}, "declined"), ({"liquor_pct": 30}, "declined"),
    ({"incurred": 30_000}, "declined"), ({"years": 2}, "declined"),
])
def test_prairie(change, status):
    assert CARRIERS["prairie"].decide({**PRAIRIE, **change}).status == status


@pytest.mark.parametrize("slug", list(CARRIERS))
def test_every_carriers_private_rules_are_at_least_as_strict_as_its_guide(slug):
    """Each published rule names a fact some field carries; checked end to end in evals/appetite_eval.py."""
    carrier = CARRIERS[slug]
    assert carrier.appetite and carrier.appetite_summary
    # The unseen portal keeps its facts on one page; its gate and review steps carry none.
    assert len(carrier.pages) == (1 if slug in UNSEEN else 3) and all(carrier.page_fields(p.number) for p in carrier.pages)


# --- Forms ----------------------------------------------------------------------
def test_a_field_shown_only_for_roofers_is_required_only_for_roofers():
    _, errors = validate_page(GRANITE, 2, {"full_time_employees": "8", "gross_sales_thousands": "900"},
                              {"business_class": "Roofing contractor"})
    assert any("height" in e["message"] for e in errors)
    _, errors = validate_page(GRANITE, 2, {"full_time_employees": "8", "gross_sales_thousands": "900"},
                              {"business_class": "Restaurant"})
    assert errors == []


@pytest.mark.parametrize("slug, field, page, bad, good", [
    ("granite", "policy_effective", 3, "2027-02-01", "02/01/2027"),
    ("granite", "fein", 1, "123456789", "12-3456789"),
    ("harborline", "location_state", 1, "Texas", "TX"),
    ("lakeside", "start_date", 1, "02/01/2027", "2027-02-01"),
    ("ridgeline", "receipts", 2, "$900,000", "900,000"),
])
def test_portals_check_formats_like_real_ones(slug, field, page, bad, good):
    carrier = CARRIERS[slug]

    def error_for(value):
        _, errors = validate_page(carrier, page, {field: value}, {})
        return [e for e in errors if e["field"] == field]
    assert error_for(bad) and not error_for(good)


def test_money_accepts_commas():
    data, _ = validate_form(CARRIERS["harborline"], {"annual_revenue": "1,250,000"})
    assert data["annual_revenue"] == 1_250_000


# --- Portals over HTTP ------------------------------------------------------------
def fill(client, slug, values):
    carrier = CARRIERS[slug]
    client.post(f"/portals/{slug}/login", data={"agency_code": "A1", "password": config.PORTAL_PASSWORD})
    for page in carrier.pages:
        names = {f.name for f in carrier.page_fields(page.number)}
        r = client.post(f"/portals/{slug}/quote/{page.number}", data={k: v for k, v in values.items() if k in names})
        assert r.status_code == 200, r.text
    return client.post(f"/portals/{slug}/quote/confirm", data={"attest": "yes"})


GRANITE_FORM = {"insured_name": "Ace Roofing", "fein": "12-3456789", "mailing_address": "1 Main St",
                "risk_state": "TX", "business_class": "Roofing contractor", "yrs_in_business": "5",
                "full_time_employees": "8", "gross_sales_thousands": "900", "max_height_ft": "30", "hot_work": "no",
                "policy_effective": "02/01/2027", "occurrence_limit": "1,000,000", "aggregate_limit": "2000000",
                "deductible": "1000", "losses_3yr": "0"}


def result(html):
    return dict(re.findall(r"<dt>(.*?)</dt><dd>(.*?)</dd>", html))


def test_a_full_quote_through_the_portal(no_hazards):
    client = TestClient(main.app)
    r = fill(client, "granite", GRANITE_FORM)
    shown = result(r.text)
    assert shown["Status"] == "Quoted" and shown["Annual premium"] == "$10,080"
    assert shown["Reference"].startswith("GM-") and "Quote valid until" in shown
    with Session(db.get_engine()) as s:
        [saved] = s.exec(select(db.PortalSubmission)).all()
    assert json.loads(saved.received_json)["gross_sales_thousands"] == 900 and saved.premium == 10_080


def test_the_portal_needs_a_login(no_hazards):
    r = TestClient(main.app).get("/portals/granite/quote/1")
    assert "Please sign in" in r.text


def test_a_wrong_password_is_refused():
    r = TestClient(main.app).post("/portals/granite/login", data={"agency_code": "A", "password": "nope"})
    assert "That password isn" in r.text


def test_errors_are_shown_next_to_the_field(no_hazards):
    client = TestClient(main.app)
    client.post("/portals/granite/login", data={"agency_code": "A", "password": config.PORTAL_PASSWORD})
    r = client.post("/portals/granite/quote/1", data={**GRANITE_FORM, "fein": "123"})
    assert r.status_code == 422 and "Enter the FEIN as 12-3456789." in r.text


def test_pages_must_be_filled_in_order(no_hazards):
    client = TestClient(main.app)
    client.post("/portals/granite/login", data={"agency_code": "A", "password": config.PORTAL_PASSWORD})
    assert client.get("/portals/granite/quote/3").url.path == "/portals/granite/quote/1"


def test_the_confirm_box_is_required(no_hazards):
    client = TestClient(main.app)
    client.post("/portals/granite/login", data={"agency_code": "A", "password": config.PORTAL_PASSWORD})
    for page in GRANITE.pages:
        client.post(f"/portals/granite/quote/{page.number}", data=GRANITE_FORM)
    r = client.post("/portals/granite/quote/confirm", data={})
    assert r.status_code == 422 and "confirm" in r.text


# --- Hazards: each happens once per quote, so an agent that recovers gets through ----
def test_granite_logs_you_out_once_and_keeps_your_pages():
    client = TestClient(main.app)
    client.post("/portals/granite/login", data={"agency_code": "A", "password": config.PORTAL_PASSWORD})
    r = client.post("/portals/granite/quote/1", data=GRANITE_FORM)
    assert "session has expired" in r.text
    r = client.post("/portals/granite/login", data={"agency_code": "A", "password": config.PORTAL_PASSWORD,
                                                    "next": "/portals/granite/quote/2"})
    assert r.url.path == "/portals/granite/quote/2"
    for n in (2, 3):
        assert client.post(f"/portals/granite/quote/{n}", data=GRANITE_FORM).status_code == 200
    assert result(client.post("/portals/granite/quote/confirm", data={"attest": "yes"}).text)["Status"] == "Quoted"


def test_harborline_fails_once_then_works():
    client = TestClient(main.app)
    client.post("/portals/harborline/login", data={"agency_code": "A", "password": config.PORTAL_PASSWORD})
    page1 = {"applicant_legal_name": "Ace", "location_state": "TX", "operations": "Roofing",
             "class_code": "G-900 General small business", "effective_date": "02/01/2027"}
    client.post("/portals/harborline/quote/1", data=page1)
    page2 = {"annual_revenue": "900000", "headcount": "8", "prior_claims": "0"}
    assert client.post("/portals/harborline/quote/2", data=page2).status_code == 503
    assert client.post("/portals/harborline/quote/2", data=page2).status_code == 200


def test_lakeside_is_slow_once(monkeypatch):
    waits = []
    monkeypatch.setattr("app.routes.portals.time.sleep", waits.append)
    client = TestClient(main.app)
    client.post("/portals/lakeside/login", data={"agency_code": "A", "password": config.PORTAL_PASSWORD})
    client.post("/portals/lakeside/quote/1", data={"business_name": "Sunny", "state": "TX", "business_type": "Daycare",
                                                   "years_operating": "4", "start_date": "2027-02-01"})
    client.get("/portals/lakeside/quote/2")
    client.get("/portals/lakeside/quote/2")
    assert waits == [2.0]
