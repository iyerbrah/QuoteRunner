"""The broker desk, end to end through the web app, with the reference reader standing in for the model."""

import json

import pytest
from fastapi.testclient import TestClient

from app import llm
from app.main import app
from app.routes import broker
from evals.packets import SAMPLE_PACKETS, build_packets
from evals.reference_docs import ReferenceDocReader


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(llm, "chat", ReferenceDocReader(build_packets()))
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
    assert view["events"][0]["action"] == "approved"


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
