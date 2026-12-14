"""Tests for the field-mapping half of the submission agent (the browser loop: test_submit_browser.py)."""

import pytest
from fastapi.testclient import TestClient

from app import config, db, llm, main
from app.agent import submit
from app.agent.submit import FieldMap
from app.carriers import CARRIERS, PortalField
from evals.reference_mappings import as_field_maps, as_tool_answer
from fakes import FakeLLM


@pytest.fixture(autouse=True)
def wiring(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(config, "PORTAL_HAZARDS", False)
    fake = FakeLLM()
    monkeypatch.setattr(llm, "chat", fake)
    return fake


def page_html(slug, number):
    client = TestClient(main.app)
    client.post(f"/portals/{slug}/login", data={"agency_code": "A", "password": config.PORTAL_PASSWORD})
    return client.get(f"/portals/{slug}/quote/{number}").text


# --- Reading forms --------------------------------------------------------------
def test_reads_a_portal_page_like_any_website():
    fields = submit.read_form(page_html("granite", 1))
    assert [f.name for f in fields] == [f.name for f in CARRIERS["granite"].page_fields(1)]
    fein = next(f for f in fields if f.name == "fein")
    assert fein.hint == "Format 12-3456789" and fein.pattern
    assert "Roofing contractor" in next(f for f in fields if f.name == "business_class").options


def page2_for(business_class):
    client = TestClient(main.app)
    client.post("/portals/granite/login", data={"agency_code": "A", "password": config.PORTAL_PASSWORD})
    page1 = {"insured_name": "A", "mailing_address": "1 Main", "risk_state": "TX",
             "business_class": business_class, "yrs_in_business": "3"}
    client.post("/portals/granite/quote/1", data=page1)
    return {f.name: f for f in submit.read_form(client.get("/portals/granite/quote/2").text)}


def test_a_page_shows_fields_that_depend_on_an_earlier_answer_only_when_they_apply():
    assert "max_height_ft" in page2_for("Roofing contractor")
    assert "max_height_ft" not in page2_for("Restaurant")


def test_reads_which_fields_depend_on_an_answer_on_the_same_page():
    client = TestClient(main.app)
    client.post("/portals/ridgeline/login", data={"agency_code": "A", "password": config.PORTAL_PASSWORD})
    client.post("/portals/ridgeline/quote/1", data={"firm_name": "A", "fein": "12-3456789", "state": "TX",
                                                    "trade": "Commercial roofing", "years_experience": "4"})
    fields = {f.name: f for f in submit.read_form(client.get("/portals/ridgeline/quote/2").text)}
    assert fields["subs_pct"].show_if == ("subs_used", ["yes"])
    assert fields["crew_size"].show_if is None


@pytest.mark.parametrize("field, fmt", [
    (PortalField(name="d", label="Effective", type="date", hint="MM/DD/YYYY", pattern="x"), "%m/%d/%Y"),
    (PortalField(name="d", label="Coverage start date", type="date"), "%Y-%m-%d"),     # a native date picker
])
def test_the_date_format_comes_from_the_form(field, fmt):
    assert submit.date_format(field) == fmt


def test_a_field_shown_only_for_roofers_is_not_needed_for_a_restaurant():
    answers = {"business_name": "Rosa's", "state": "TX", "industry_category": "restaurant", "years_in_business": 3,
               "fein": "12-3456789", "mailing_address": "1 Main St", "num_employees": 5,
               "annual_revenue_usd": 900_000}
    out = submit.build_payload(as_field_maps("granite"), CARRIERS["granite"].page_fields(1) +
                               CARRIERS["granite"].page_fields(2), answers)
    assert out.missing == [] and "max_height_ft" not in out.values


def test_a_value_the_dropdown_cannot_express_is_unmatched_not_rounded():
    answers = {"deductible": 750}
    field = next(f for f in CARRIERS["granite"].fields if f.name == "deductible")
    out = submit.build_payload(as_field_maps("granite"), [field], answers)
    assert out.values == {} and out.unmatched


def test_a_missing_application_fact_is_asked_for_whatever_the_industry():
    """The mailing address is on every application: a restaurant without one needs info,
    it isn't 'a field for another kind of business'."""
    answers = {"industry_category": "restaurant", "business_name": "Golden Kitchen"}
    field = next(f for f in CARRIERS["granite"].fields if f.name == "mailing_address")
    out = submit.build_payload(as_field_maps("granite"), [field], answers)
    assert out.unmatched == [] and [m for _, m in out.missing] == ["Mailing address"]


# --- What code does with the model's mapping ------------------------------------
def test_dollars_never_go_in_a_count_box_and_counts_never_in_a_money_box():
    """Quotes run 5: two of three samples put the dollars incurred in Lakeside's
    'Prior losses (3 years)', a plain number box. Code now refuses that mapping."""
    lakeside = {f.name: f for f in CARRIERS["lakeside"].fields}
    wrong = [FieldMap(portal_field="prior_losses", source="total_incurred_3yr", transform="as_is"),
             FieldMap(portal_field="revenue", source="num_employees", transform="as_is")]
    assert submit.check_mapping(wrong, list(lakeside.values())) == {}
    right = [FieldMap(portal_field="prior_losses", source="prior_claims_3yr", transform="as_is"),
             FieldMap(portal_field="revenue", source="annual_revenue_usd", transform="as_is")]
    assert set(submit.check_mapping(right, list(lakeside.values()))) == {"prior_losses", "revenue"}


def test_other_goes_only_to_a_catch_all_option():
    """Quotes run 9: two samples sent Prairie 'Service business' for businesses that are only
    'other' to us. A specific class nobody stated is an invented value."""
    prairie = list(CARRIERS["prairie"].fields)
    m = [FieldMap(portal_field="category", source="industry_category", transform="choice",
                  option_map={"restaurant": "Restaurant", "other": "Service business"})]
    assert submit.check_mapping(m, prairie)["category"].option_map == {"restaurant": "Restaurant"}
    lakeside = list(CARRIERS["lakeside"].fields)
    m = [FieldMap(portal_field="business_type", source="industry_category", transform="choice",
                  option_map={"daycare": "Daycare", "other": "Other"})]
    assert submit.check_mapping(m, lakeside)["business_type"].option_map == {"daycare": "Daycare", "other": "Other"}


def test_every_reference_mapping_passes_the_code_checks():
    for slug in CARRIERS:
        fields = CARRIERS[slug].fields
        maps = [m for m in as_field_maps(slug).values() if m.source]
        assert set(submit.check_mapping(maps, fields)) == {m.portal_field for m in maps}, slug


FIELDS = [PortalField(name="sales_k", label="Sales", type="number", hint="in thousands"),
          PortalField(name="sales", label="Sales ($)", type="number"),
          PortalField(name="kind", label="Kind", type="select", options=["Diner", "Other"]),
          PortalField(name="pool", label="Pool", type="select", options=["yes", "no"])]


def test_dollar_units_follow_the_forms_words_not_the_model():
    maps = [submit.FieldMap(portal_field="sales_k", source="annual_revenue_usd", transform="as_is"),
            submit.FieldMap(portal_field="sales", source="annual_revenue_usd", transform="thousands")]
    kept = submit.check_mapping(maps, FIELDS)
    assert kept["sales_k"].transform == "thousands" and kept["sales"].transform == "as_is"


def test_invalid_mappings_are_dropped():
    maps = [submit.FieldMap(portal_field="nope", source="state"),                      # not on the form
            submit.FieldMap(portal_field="sales", source="favourite_colour"),          # not our field
            submit.FieldMap(portal_field="pool", source="num_employees", transform="yes_no"),  # not yes/no
            submit.FieldMap(portal_field="kind", source="industry_category", transform="choice",
                            option_map={"restaurant": "Bistro"})]                     # option not on form
    assert submit.check_mapping(maps, FIELDS) == {}


def test_a_backwards_dropdown_map_is_flipped_only_where_unambiguous():
    flipped = submit._orient({"Diner": "restaurant", "Other": "other", "Cafe": "other"},
                             ["restaurant", "other", "roofing"], ["Diner", "Other", "Cafe"])
    assert flipped == {"restaurant": "Diner"}   # "other" had two options: left out, not guessed


def test_required_fields_left_unmapped_get_one_focused_retry(monkeypatch):
    def mapper(portal_fields):
        answer = as_tool_answer(portal_fields)
        if len(portal_fields) > 1:       # every full-page call forgets "headcount"
            for f in answer["fields"]:
                if f["portal_field"] == "headcount":
                    f["source"] = None
        return answer

    fake = FakeLLM(mapper=mapper)
    monkeypatch.setattr(llm, "chat", fake)
    mapping = submit.get_mapping("harborline", CARRIERS["harborline"].page_fields(2))
    assert mapping["headcount"].source == "num_employees"
    assert len(fake.calls) == 2 * submit.MAPPING_SAMPLES   # the full page, then just "headcount"


def test_dates_always_use_the_date_transform():
    field = PortalField(name="eff", label="Effective", type="text")
    kept = submit.check_mapping([FieldMap(portal_field="eff", source="effective_date", transform="as_is")], [field])
    assert kept["eff"].transform == "date"


def test_consensus_keeps_only_what_most_samples_agree_on():
    """The real failure that motivated this: one sample mapped roofing to "Restaurant"."""
    good = {"restaurant": "Restaurant", "daycare": "Daycare"}
    samples = [
        {"business_type": submit.FieldMap(portal_field="business_type", source="industry_category",
                                          transform="choice", option_map={"roofing": "Restaurant", "daycare": "Daycare"})},
        {"business_type": submit.FieldMap(portal_field="business_type", source="industry_category",
                                          transform="choice", option_map=good)},
        {"business_type": submit.FieldMap(portal_field="business_type", source="industry_category",
                                          transform="choice", option_map=good)},
    ]
    agreed = submit.consensus(samples)
    assert agreed["business_type"].option_map == good          # roofing -> Restaurant was outvoted


def test_consensus_drops_a_field_the_samples_disagree_on():
    samples = [{"x": submit.FieldMap(portal_field="x", source=src)} for src in ("num_employees", "num_vehicles", None)]
    assert submit.consensus(samples) == {}


def test_the_mapping_call_says_what_it_is_for_so_ops_can_attribute_its_cost(wiring):
    submit.get_mapping("granite", CARRIERS["granite"].page_fields(1))
    assert wiring.calls and all(c["purpose"] == "map_fields" for c in wiring.calls)
