"""E7, the carrier follow-up eval: the loop end to end through the API, offline (reference
mapping, plain HTTP), on two applications that each draw carrier questions."""

import json

import pytest

from evals import followup_eval, quotes


@pytest.fixture
def two_with_questions(monkeypatch):
    docs = quotes.latest_docs_report()
    apps = [a for a in quotes.applications_from_report(docs) if a["packet_id"] in (2, 16)]
    monkeypatch.setattr(quotes, "applications_from_report", lambda report: apps)
    monkeypatch.setattr("app.routes.portals.time.sleep", lambda s: None)


def test_every_question_is_routed_answered_cited_and_resent_to_that_carrier_only(two_with_questions):
    report = followup_eval.run(driver="http", offline=True, save=False)
    s, rows = report["summary"], report["rows"]
    assert s["businesses"] == 2 and s["setup_failures"] == 0
    assert s["cases"] == len(rows) >= 4
    assert s["failed"] == [] and s["cases_all_checks_passed"] == s["cases"]
    assert s["invented_after_resubmit"] == 0
    assert {r["asked"] for r in rows} == {"owner", "broker"}           # both routes exercised
    assert any(r["round"] == 2 for r in rows)                          # a carrier that asked twice
    assert all(r["refused"]["empty"] and r["refused"]["edit_unasked_field"] for r in rows)
    assert all(r["refused"]["owner_on_broker_question"] for r in rows if r["asked"] == "broker")
    assert s["cost_usd"] == 0.0                                        # offline: no model calls


def test_routing_is_written_out_by_hand():
    assert followup_eval.expected_route(["prior_claims_3yr"]) == "owner"
    assert followup_eval.expected_route(["mailing_address"]) == "broker"
    assert followup_eval.expected_route(["prior_claims_3yr", "open_claims"]) == "broker"
    assert followup_eval.typed(1_200_000) == "$1,200,000" and followup_eval.typed(3) == "3"


def test_the_committed_report_adds_up():
    paths = sorted(followup_eval.REPORTS_DIR.glob("followups-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    report = json.loads(paths[-1].read_text())
    s, rows = report["summary"], report["rows"]
    assert s["cases"] == len(rows) == s["to_owner"] + s["to_broker"] + sum("asked" not in r for r in rows)
    assert s["checks_run"] == sum(len(r["checks"]) for r in rows)
    assert s["checks_passed"] == sum(sum(v is True for v in r["checks"].values()) for r in rows)
    assert s["cases_all_checks_passed"] == sum(all(r["checks"].values()) for r in rows)
    assert report["config"]["notes"]
