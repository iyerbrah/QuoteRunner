"""Citation checks: a value is kept only if its quote is in the document and states it."""

import pytest

from app.agent.citations import dates_in, find_quote, numbers_in, supports

DOC = "Named Insured:  Lone Star   Roofing LLC\nLocation: Houston, TX\nWe’ve had no claims.\nRevenue $1.2M"


def test_quote_found_exactly_or_ignoring_case_spacing_and_quote_style():
    assert find_quote(DOC, "Houston, TX") == (DOC.index("Houston"), DOC.index("Houston") + len("Houston, TX"))
    start, end = find_quote(DOC, "named insured: lone star roofing llc")
    assert DOC[start:end] == "Named Insured:  Lone Star   Roofing LLC"
    assert DOC[slice(*find_quote(DOC, "We've had no claims"))] == "We’ve had no claims"


@pytest.mark.parametrize("quote", ["Dallas, TX", "Lone Star Roofing Inc", "", "R"])
def test_quote_not_in_document_is_rejected(quote):
    assert find_quote(DOC, quote) is None


def test_numbers_in_every_common_format():
    assert numbers_in("Revenue $1.2M; 1,250,000 sales; twelve trucks; 30% liquor; 45 ft; 8 men") >= \
        {1_200_000, 1_250_000, 12, 30, 45, 8}
    assert 0 in numbers_in("No claims in the last three years")


def test_dates_in_every_common_format():
    assert dates_in("eff 01/15/2027, renews January 1, 2027, or 2026-03-04") == \
        {"2027-01-15", "2027-01-01", "2026-03-04"}
    assert dates_in("13/45/2027") == set()


@pytest.mark.parametrize("field,value,quote,ok", [
    ("num_employees", 12, "12 EE", True),
    ("num_employees", 12, "We have 10 employees", False),        # the model's number isn't in the quote
    ("annual_revenue_usd", 1_200_000, "Rev $1.2M", True),
    ("state", "TX", "Houston, TX 77002", True),
    ("state", "TX", "based in Texas", True),
    ("state", "TX", "based in Oklahoma", False),
    ("has_pool", False, "No pool on the premises.", True),
    ("has_pool", True, "No pool on the premises.", False),      # yes/no read backwards
    ("has_pool", True, "We serve beer and wine.", False),       # a quote about something else
    ("serves_alcohol", True, "We serve beer and wine.", True),
    ("industry_category", "roofing", "commercial roofing company", True),
    ("industry_category", "restaurant", "commercial roofing company", False),
    ("effective_date", "2027-02-15", "renews on February 15, 2027", True),
    ("effective_date", "2027-02-16", "renews on February 15, 2027", False),
    ("business_name", "Pioneer Roofing Co", "Named insured: Pioneer Roofing Co", True),
    ("business_name", "Pioneer Roofing", "Insured: Summit Roofing", False),
    ("fein", "00-1234567", "FEIN: 00-1234567", True),
    ("roofing_work_type", "both", "both residential and commercial roofing", True),
    ("state_licensed", True, "State licensed: yes.", True),
    ("state_licensed", True, "Licensed for 6 children.", False),     # found by the bake-off (gpt-5.4-nano)
    ("state_licensed", False, "We are not state licensed yet.", True),
])
def test_value_must_be_readable_from_the_quote(field, value, quote, ok):
    assert supports(field, value, quote) is ok


@pytest.mark.parametrize("quote, names", [
    ("Insured: Harbor Roofing", ()),                       # a name line, from a loss run
    ("Named insured: Lone Star Roofing LLC", ()),
    ("Harbor Roofing", ["Harbor Roofing"]),                 # the name the same document gives
])
def test_a_business_name_is_not_evidence_of_what_the_business_does(quote, names):
    assert not supports("industry_category", "roofing", quote, names)


def test_the_operations_still_count_next_to_the_name():
    quote = "Named insured: Harbor Roofing\nDescription of operations: roof repair and replacement business"
    assert supports("industry_category", "roofing", quote, ["Harbor Roofing"])


def test_a_business_name_is_not_a_description_either():
    assert not supports("description", "Pioneer Roofing Co", "Pioneer Roofing Co", ["Pioneer Roofing Co"])
    assert not supports("description", "Pioneer Roofing Co", "Insured: Pioneer Roofing Co")
    assert supports("description", "roof repair and replacement business",
                    "Description of operations: roof repair and replacement business", ["Pioneer Roofing Co"])
