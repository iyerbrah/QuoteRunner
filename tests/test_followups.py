"""Carrier follow-ups: a needs_info result becomes a question for the owner or the broker,
the answer is validated, cited and audited, and only that carrier is tried again."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.agent import followups, run_feed
from app.agent.intake import IntakeState
from app.agent.workflow import SubmissionState
from app.db import BrokerSubmission, get_engine
from app.main import app
from test_broker import approved
from test_run_feed import client  # noqa: F401  (the same wired-up client fixture)


def needs_info(slug="granite", fields=("years_in_business",), name="Granite"):
    return {"carrier": slug, "carrier_name": name, "status": "needs_info", "missing_fields": list(fields),
            "missing": ["Years in business"]}


# ---------------------------------------------------------------------------
# The rules (no web)
# ---------------------------------------------------------------------------
def test_facts_about_the_business_go_to_the_owner_the_rest_to_the_broker():
    assert followups.asked_of(["years_in_business"]) == "owner"
    assert followups.asked_of(["roof_max_height_ft"]) == "owner"          # an industry question
    assert followups.asked_of(["mailing_address"]) == "broker"
    assert followups.asked_of(["years_in_business", "mailing_address"]) == "broker"
    assert followups.asked_of([]) == "broker"


def test_the_question_is_one_plain_sentence():
    assert followups.question_for("Harborline", ["years_in_business"], []) == \
        "Harborline needs one more fact: years in business."
    assert followups.question_for("Granite", ["years_in_business", "num_vehicles"], []) == \
        "Granite needs 2 more facts: years in business and business vehicles."


def test_one_open_followup_per_carrier_and_only_its_fields_are_answerable():
    state = SubmissionState()
    followups.open_followup(state, needs_info())
    followups.open_followup(state, needs_info())                   # asked again: replaced, not doubled
    followups.open_followup(state, {"carrier": "lakeside", "status": "quoted"})
    assert len(state.followups) == 1 and state.followups[0]["asked"] == "owner"
    assert followups.answerable(state) == {"years_in_business"}


def test_an_answer_is_validated_cited_and_resolves_the_followup():
    state = SubmissionState(owner_chat=IntakeState())
    followups.open_followup(state, needs_info())
    with pytest.raises(ValueError):
        followups.answer(state, "granite", {"years_in_business": "a while"}, "owner")
    with pytest.raises(ValueError):
        followups.answer(state, "granite", {}, "owner")             # an empty box is not an answer
    assert not state.followups[0]["resolved"] and "years_in_business" not in state.answers
    changes = followups.answer(state, "granite", {"years_in_business": "12"}, "owner")
    assert changes == [("years_in_business", None, 12)] and state.answers["years_in_business"] == 12
    source = state.sources["years_in_business"][0]
    assert source.kind == "owner" and source.message == 1 and "Granite needs" in source.note
    assert state.owner_chat.messages[-1] == {"role": "user", "content": "Years in business: 12"}
    assert state.followups[0]["resolved"] and followups.answerable(state) == set()
    assert followups.ready_to_resubmit(state, "granite")
    with pytest.raises(LookupError):
        followups.answer(state, "granite", {"years_in_business": "13"}, "owner")   # already answered


def test_the_owner_cannot_answer_a_brokers_question():
    state = SubmissionState()
    followups.open_followup(state, needs_info(fields=("mailing_address",)))
    with pytest.raises(PermissionError):
        followups.answer(state, "granite", {"mailing_address": "1 Main St"}, "owner")
    followups.answer(state, "granite", {"mailing_address": "1 Main St, Houston, TX 77002"}, "broker")
    assert state.sources["mailing_address"][0].kind == "broker"


# ---------------------------------------------------------------------------
# The whole loop, through the web app and the real (fictional) portal
# ---------------------------------------------------------------------------
def forget(sid, field):
    """As if nobody had stated this fact before approval (the broker marked it unknown)."""
    with Session(get_engine()) as db:
        row = db.get(BrokerSubmission, sid)
        state = SubmissionState.model_validate_json(row.state_json)
        state.answers.pop(field, None)
        state.sources.pop(field, None)
        state.unknown.append(field)
        state.carriers = ["granite"]
        row.state_json = state.model_dump_json()
        db.add(row)
        db.commit()


def test_an_owner_fact_goes_to_the_owner_and_the_carrier_is_resubmitted(client):  # noqa: F811
    sid = approved(client, "restaurant")["id"]
    forget(sid, "years_in_business")
    view = client.post(f"/api/submissions/{sid}/submit").json()
    assert view["status"] == "partial"
    [fu] = view["followups"]
    assert fu["carrier"] == "granite" and fu["asked"] == "owner" and not fu["resolved"]
    assert fu["question"] == "Granite Mutual needs one more fact: years in business."
    assert fu["fields"][0]["field"] == "years_in_business" and fu["fields"][0]["input"]["type"]
    assert any(e["actor"] == "carrier:granite" and e["action"] == "asked" for e in view["events"])
    feed = run_feed.steps(sid)
    assert any(s["kind"] == "question" and s["status"] == "needs_info" for s in feed)

    # Not before it's answered; and nothing else on the application can change now.
    assert client.post(f"/api/submissions/{sid}/carriers/granite/resubmit").status_code == 409
    assert client.post(f"/api/submissions/{sid}/fields/num_employees", json={"value": 3}).status_code == 409

    owner = TestClient(app)                     # the owner link, no broker cookie
    token = view["owner"]["url"].rsplit("/", 1)[-1]
    page = owner.get(f"/owner/{token}")
    assert page.status_code == 200
    bad = owner.post(f"/api/owner/{token}/followups/granite", json={"values": {"years_in_business": "ages"}})
    assert bad.status_code == 422 and "years in business" in bad.json()["error"]
    ok = owner.post(f"/api/owner/{token}/followups/granite", json={"values": {"years_in_business": "11"}})
    assert ok.status_code == 200 and ok.json()["followups"][0]["resolved"]

    view = client.get(f"/api/submissions/{sid}").json()
    years = next(f for s in view["sections"] for f in s["fields"] if f["field"] == "years_in_business")
    assert years["value"] == "11" and years["sources"][0]["kind"] == "owner"
    assert any(e["actor"] == "owner" and e["action"] == "answered carrier question" for e in view["events"])

    res = client.post(f"/api/submissions/{sid}/carriers/granite/resubmit")
    assert res.status_code == 200, res.text
    view = res.json()
    assert view["run_url"] == f"/submissions/{sid}/run"
    granite = next(c for c in view["carriers"] if c["slug"] == "granite")["result"]
    assert granite["status"] in ("quoted", "declined") and granite["sent"]["yrs_in_business"] == "11"
    assert view["status"] in ("quoted", "declined") and view["followups"][0]["resubmitted"]
    feed = run_feed.steps(sid)                    # the latest run: only Granite, ending in done
    assert feed[0]["kind"] == "start" and "Years in business: 11" in feed[0]["text"]
    assert {s["carrier"] for s in feed if s["carrier"]} == {"granite"} and feed[-1]["kind"] == "done"
    # Once sent, the same answer isn't sent twice.
    assert client.post(f"/api/submissions/{sid}/carriers/granite/resubmit").status_code == 409


def test_a_broker_fact_is_answered_on_the_review_page(client):  # noqa: F811
    sid = approved(client, "restaurant")["id"]
    forget(sid, "mailing_address")
    view = client.post(f"/api/submissions/{sid}/submit").json()
    [fu] = view["followups"]
    assert fu["asked"] == "broker"
    token = view["owner"]["url"].rsplit("/", 1)[-1]
    owner = TestClient(app)
    assert owner.post(f"/api/owner/{token}/followups/granite",
                      json={"values": {"mailing_address": "x"}}).status_code == 403
    stranger = TestClient(app)
    assert stranger.post(f"/api/submissions/{sid}/followups/granite",
                         json={"values": {"mailing_address": "1 Main St, Houston, TX 77002"}}).status_code == 404
    view = client.post(f"/api/submissions/{sid}/followups/granite",
                       json={"values": {"mailing_address": "1 Main St, Houston, TX 77002"}, "note": "From the owner's call"})
    assert view.status_code == 200, view.text
    view = view.json()
    assert view["followups"][0]["resolved"] and view["followups"][0]["source"] == "Broker"
    assert any(e["actor"] == "broker" and e["action"] == "answered carrier question" for e in view["events"])
    assert client.post(f"/api/submissions/{sid}/carriers/lakeside/resubmit").status_code == 404
    res = client.post(f"/api/submissions/{sid}/carriers/granite/resubmit")
    assert res.status_code == 200 and res.json()["status"] != "submitting"


def test_the_partial_renders_for_the_broker_and_for_the_owner():
    from app.web import templates
    part = templates.env.get_template("_followup.html")
    open_q = {"carrier": "granite", "carrier_name": "Granite Mutual", "question": "Granite Mutual needs one more fact: years in business.",
              "asked": "owner", "resolved": False, "resubmitted": False, "answer_text": "", "source": "",
              "fields": [{"field": "years_in_business", "label": "Years in business", "input": {"type": "int"}, "value": ""}]}
    answered = {**open_q, "resolved": True, "answer_text": "Years in business: 11", "source": "Owner chat, message 3"}
    broker = part.render(s={"id": "abc", "followups": [answered]})
    assert 'data-url="/api/submissions/abc/followups"' in broker and "followup-resubmit" in broker
    assert 'data-resubmit="/api/submissions/abc/carriers"' in broker and "/static/followup.js" in broker
    owner = part.render(followups=[open_q], followup_url="/api/owner/tok/followups")
    assert 'data-url="/api/owner/tok/followups"' in owner and 'name="years_in_business"' in owner
    assert "followup-resubmit" not in owner and "data-resubmit" not in owner
    assert part.render(s={"id": "abc", "followups": []}).strip() == ""
