"""The CI eval check must pass on the real code and fail when the pipeline breaks.

These use a few perfect applications over HTTP, so they run in a second; CI also
runs the full check in Chromium (python -m evals.check)."""

import pytest

from app import config, db, llm
from app.agent import submit
from evals import check, quotes

PACKETS = [1, 4, 9, 18]     # a daycare, a roofer, a daycare with a pool, a restaurant with open claims


@pytest.fixture(autouse=True)
def isolate(monkeypatch):
    """check() swaps the database and the LLM; put them back afterwards. No slow page."""
    for obj, name in [(config, "DB_PATH"), (db, "_engine"), (llm, "chat")]:
        monkeypatch.setattr(obj, name, getattr(obj, name))
    monkeypatch.setattr("app.routes.portals.time.sleep", lambda s: None)


def run_check():
    return check.check("http", applications=quotes.applications_from_truth(PACKETS))


def test_passes_on_the_current_code():
    assert run_check() == []


def test_fails_if_units_stop_being_converted(monkeypatch):
    real = submit.apply_transform

    def no_thousands(m, value, field):   # a bug: revenue sent in dollars to a form that wants thousands
        return str(value) if m.transform == "thousands" else real(m, value, field)

    monkeypatch.setattr(submit, "apply_transform", no_thousands)
    assert any("approved application" in f for f in run_check())


def test_fails_if_a_value_without_a_source_reaches_a_carrier(monkeypatch):
    real = submit.build_payload

    def leaky(mapping, fields, answers, earlier=None):    # a bug: fill blanks with a typical value
        out = real(mapping, fields, answers, earlier)
        for f in fields:
            if f.type == "number" and f.name not in out.values and not f.show_if:
                out.values[f.name] = "0"
        out.missing = []
        return out

    monkeypatch.setattr(submit, "build_payload", leaky)
    monkeypatch.setattr("app.agent.submit_browser.build_payload", leaky)
    assert any("invented" in f for f in run_check())


def test_fails_if_a_retry_goes_past_the_brokers_limit(monkeypatch):
    monkeypatch.setattr("app.agent.submit_browser.deductible_retry",
                        lambda result, answers, allowed: 5000 if "deductible" in result.condition.lower() else None)
    assert any("decisions" in f or "approved application" in f for f in check.check(
        "http", applications=quotes.applications_from_truth(list(range(1, 21)))))
