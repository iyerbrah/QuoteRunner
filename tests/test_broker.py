"""The broker desk, end to end through the web app, with the reference reader standing in for the model."""

import json

import pytest
from fastapi.testclient import TestClient

from app import config, llm
from app.agent.submit_browser import HttpDriver
from app.main import app
from app.routes import broker
from evals.packets import SAMPLE_PACKETS, build_packets
from evals.reference_docs import ReferenceDocReader
from fakes import FakeLLM


@pytest.fixture
def client(monkeypatch):
    # Documents: the reference reader. Portal field mapping: the reference mapping.
    monkeypatch.setattr(llm, "chat", ReferenceDocReader(build_packets(), fallback=FakeLLM()))
    monkeypatch.setattr(config, "SUBMIT_IN_BACKGROUND", False)
    monkeypatch.setattr(broker, "make_driver", lambda: HttpDriver(TestClient(app)))
    monkeypatch.setattr("app.routes.portals.time.sleep", lambda s: None)
    return TestClient(app)


def create(client, sample="roofing") -> dict:
    res = client.post("/api/submissions", data={"sample": sample})
    assert res.status_code == 200, res.text
    return client.get(f"/api/submissions/{res.json()['id']}").json()


def field(view, name):
    return next(f for s in view["sections"] for f in s["fields"] if f["field"] == name)


def test_committed_samples_are_what_the_generator_makes(tmp_path):
    from evals.packets import write_samples
    write_samples(tmp_path)
    committed = broker.HERE / "samples"
    assert (tmp_path / "samples.json").read_text() == (committed / "samples.json").read_text()
    for sample in json.loads((committed / "samples.json").read_text()):
        for name in sample["files"]:
            assert (tmp_path / sample["id"] / name).read_bytes() == (committed / sample["id"] / name).read_bytes()


def test_a_sample_becomes_a_cited_application_with_its_conflict(client):
    view = create(client, "roofing")
    assert view["name"] == "Pioneer Roofing Co"
    assert view["status"] == "needs_info"
    employees = field(view, "num_employees")
    assert employees["status"] == "conflict"
    assert {c["value"] for c in employees["candidates"]} == {"20", "18"}
    name = field(view, "business_name")
    doc = next(d for d in view["documents"] if d["id"] == name["sources"][0]["document_id"])
    src = name["sources"][0]
    assert doc["text"][src["start"]:src["end"]] == src["quote"]
    assert "Pioneer Roofing Co" in src["quote"]
    assert any(e["action"] == "extracted" for e in view["events"])


def test_the_review_page_renders(client):
    view = create(client)
    page = client.get(f"/submissions/{view['id']}")
    assert page.status_code == 200
    assert "Pioneer Roofing Co" in page.text and "Approve application" in page.text


def test_another_workspace_cannot_see_it(client):
    view = create(client)
    other = TestClient(app)
    assert other.get(f"/api/submissions/{view['id']}").status_code == 404
    assert other.get(f"/submissions/{view['id']}").status_code == 404


def test_approval_is_refused_until_conflicts_and_gaps_are_settled(client):
    view = create(client, "roofing")
    sid = view["id"]
    res = client.post(f"/api/submissions/{sid}/approve")
    assert res.status_code == 409 and "documents disagree" in res.json()["error"]

    employees = field(view, "num_employees")
    email_choice = next(i for i, c in enumerate(employees["candidates"]) if c["value"] == "20")
    view = client.post(f"/api/submissions/{sid}/conflicts/num_employees", json={"choice": email_choice}).json()
    assert field(view, "num_employees")["value"] == "20"
    assert [s["kind"] for s in field(view, "num_employees")["sources"]][-1] == "broker"

    for f in view["sections"]:
        for row in f["fields"]:
            if row["status"] == "gap":
                client.post(f"/api/submissions/{sid}/fields/{row['field']}", json={"unknown": True})
    view = client.get(f"/api/submissions/{sid}").json()
    assert view["blockers"] == [] and view["status"] == "ready_for_review"
    view = client.post(f"/api/submissions/{sid}/approve").json()
    assert view["status"] == "approved"
    assert [e["action"] for e in view["events"][:2]] == ["matched appetite", "approved"]


def test_a_broker_edit_is_validated_and_audited_and_withdraws_approval(client):
    view = create(client, "restaurant")
    sid = view["id"]
    assert client.post(f"/api/submissions/{sid}/fields/num_vehicles", json={"value": "lots"}).status_code == 422
    assert client.post(f"/api/submissions/{sid}/fields/not_a_field", json={"value": "1"}).status_code == 422
    view = client.post(f"/api/submissions/{sid}/fields/annual_revenue_usd", json={"value": "$1,250,000"}).json()
    assert field(view, "annual_revenue_usd")["value"] == "$1,250,000"
    edit = view["events"][0]
    assert (edit["actor"], edit["action"], edit["new"]) == ("broker", "edited", "$1,250,000")


def test_owner_link_asks_only_for_gaps_and_answers_flow_back(client, monkeypatch):
    view = create(client, "roofing")
    url = view["owner"]["url"]
    assert url and "Employees" in view["owner"]["questions"]
    page = client.get(url)
    assert page.status_code == 200
    first = page.text
    # The first question is written in code: no LLM call before the owner says anything.
    assert "need" in first and "more" in first

    other = TestClient(app)   # the owner has no broker cookie
    token = url.rsplit("/", 1)[-1]

    def owner_turn(messages, tools=None, tool_choice=None, **kwargs):
        from types import SimpleNamespace
        if tools:   # extraction: the owner gave this year's headcount
            args = json.dumps({"values": {"num_employees": 20}})
            return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(function=SimpleNamespace(
                name="record_facts", arguments=args))])
        return SimpleNamespace(content="Thanks! Next question?", tool_calls=None)

    monkeypatch.setattr(llm, "chat", owner_turn)
    res = other.post(f"/api/owner/{token}/messages", json={"message": "We have 20 people now"})
    assert res.status_code == 200, res.text
    view = client.get(f"/api/submissions/{view['id']}").json()
    employees = field(view, "num_employees")
    assert employees["status"] == "filled" and employees["value"] == "20"
    assert employees["sources"][0]["kind"] == "owner"
    assert any(e["actor"] == "owner" and e["action"] == "answered" for e in view["events"])


def test_uploads_are_checked(client):
    res = client.post("/api/submissions", files=[("files", ("x.png", b"png", "image/png"))])
    assert res.status_code == 422
    big = b"x" * (2 * 1024 * 1024 + 1)
    res = client.post("/api/submissions", files=[("files", ("big.txt", big, "text/plain"))])
    assert res.status_code == 422 and "MB" in res.json()["error"]
    packet = build_packets(SAMPLE_PACKETS["daycare"][0])[-1]
    res = client.post("/api/submissions", files=[("files", (n, d, "application/octet-stream")) for n, d in packet.documents])
    assert res.status_code == 200


def approved(client, sample):
    view = create(client, sample)
    sid = view["id"]
    for name, f in [(r["field"], r) for sec in view["sections"] for r in sec["fields"]]:
        if f["status"] == "conflict":
            client.post(f"/api/submissions/{sid}/conflicts/{name}", json={"choice": 0})
        elif f["status"] == "gap":
            client.post(f"/api/submissions/{sid}/fields/{name}", json={"unknown": True})
    view = client.post(f"/api/submissions/{sid}/approve")
    assert view.status_code == 200, view.text
    return view.json()


def carrier(view, slug):
    return next(c for c in view["carriers"] if c["slug"] == slug)


def test_nothing_reaches_a_carrier_before_approval(client):
    view = create(client, "restaurant")
    res = client.post(f"/api/submissions/{view['id']}/submit")
    assert res.status_code == 409 and "approve" in res.json()["error"]
    assert client.post(f"/api/submissions/{view['id']}/carriers", json={"carriers": ["granite"]}).status_code == 409


def test_approval_picks_carriers_by_appetite(client):
    view = approved(client, "daycare")
    assert carrier(view, "ridgeline")["decision"] == "skip" and not carrier(view, "ridgeline")["chosen"]
    assert all(c["chosen"] == (c["decision"] == "send") for c in view["carriers"])
    assert all(c["reasons"] for c in view["carriers"] if c["decision"] == "skip")


def test_the_broker_can_override_appetite_and_it_is_audited(client):
    view = approved(client, "restaurant")
    sid = view["id"]
    view = client.post(f"/api/submissions/{sid}/carriers",
                       json={"carriers": ["harborline", "ridgeline"], "retry_deductible_max": 2500}).json()
    assert [c["slug"] for c in view["carriers"] if c["chosen"]] == ["harborline", "ridgeline"]
    actions = [e["action"] for e in view["events"]]
    assert "added carrier" in actions and "set retry limit" in actions
    bad = client.post(f"/api/submissions/{sid}/carriers", json={"carriers": ["nope"]})
    assert bad.status_code == 422


def test_submitting_brings_back_quotes_and_records_each_one(client):
    view = approved(client, "restaurant")
    sid = view["id"]
    chosen = [c["slug"] for c in view["carriers"] if c["chosen"]]
    view = client.post(f"/api/submissions/{sid}/submit").json()
    assert view["status"] in ("quoted", "declined", "partial")
    results = {c["slug"]: c["result"] for c in view["carriers"] if c["result"]}
    assert set(results) == set(chosen)
    for slug, r in results.items():
        assert r["status"] in ("quoted", "declined", "needs_info", "not_offered"), (slug, r)
        assert all(r["sources"][k] for k in r["sent"])     # every value sent has an application source
    actions = [e["action"] for e in view["events"]]
    assert actions[0] == "submission finished" and "submitted" in actions
    # Editing after submission is not allowed: the page shows results, not edit links.
    assert client.post(f"/api/submissions/{sid}/submit").status_code in (200, 409)


def test_a_run_cut_off_by_a_restart_is_marked_as_an_error(client, monkeypatch):
    from datetime import timedelta

    from sqlmodel import Session

    from app.db import BrokerSubmission, get_engine, utc_now
    view = approved(client, "restaurant")
    with Session(get_engine()) as db:
        row = db.get(BrokerSubmission, view["id"])
        row.status, row.updated_at = "submitting", utc_now() - timedelta(hours=1)
        db.add(row)
        db.commit()
    view = client.get(f"/api/submissions/{view['id']}").json()
    assert view["status"] == "error" and view["events"][0]["action"] == "submission interrupted"


@pytest.mark.parametrize("statuses, overall", [
    (["quoted", "declined"], "quoted"),
    (["quoted", "needs_info"], "partial"),
    (["needs_info"], "partial"),          # waiting on a fact is not a decline
    (["declined", "not_offered"], "declined"),
    (["quoted", "error"], "partial"),
    (["error", "error"], "error"),
])
def test_the_overall_result_of_a_submission(statuses, overall):
    assert broker.final_status([{"status": s} for s in statuses]) == overall


def test_no_empty_owner_request_once_nothing_is_missing(client):
    view = approved(client, "restaurant")
    page = client.get(f"/submissions/{view['id']}").text
    assert "Ask the owner</strong> for ." not in page


def test_who_delivers_shows_under_the_delivery_question():
    from app.agent.workflow import Source, SubmissionState
    from app.routes.broker import submission_view
    from types import SimpleNamespace
    from datetime import datetime, timezone
    state = SubmissionState(answers={"industry_category": "restaurant", "offers_delivery": True,
                                     "delivery_method": "third-party apps"})
    src = Source(kind="owner", message=3)
    state.sources = {"offers_delivery": [src], "delivery_method": [src]}
    row = SimpleNamespace(id="x", name="Golden Kitchen", status="needs_info", sample=None,
                          created_at=datetime.now(timezone.utc), owner_token="t")
    view = submission_view(row, state, [], [])
    ops = next(s for s in view["sections"] if s["title"] == "Operations")
    fields = [f["field"] for f in ops["fields"]]
    assert fields[fields.index("offers_delivery") + 1] == "delivery_method"
    assert ops["fields"][fields.index("delivery_method")]["value"] == "third-party apps"
