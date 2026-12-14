"""The broker memo API and its partial: workspace-checked, audited, sign-off only once a quote exists."""

import uuid

import pytest
from fastapi.testclient import TestClient
from jinja2 import Environment, FileSystemLoader
from sqlmodel import Session, select

from app.agent.advice import build_memo
from app.db import BrokerSubmission, Event, get_engine
from app.main import app
from app.web import HERE, WORKSPACE_COOKIE
from test_advice import kitchen, quote

WORKSPACE = "a" * 32


def make_submission(*quotes) -> str:
    sid = uuid.uuid4().hex[:12]
    state = kitchen(*quotes)
    with Session(get_engine()) as db:
        db.add(BrokerSubmission(id=sid, workspace_id=WORKSPACE, owner_token=uuid.uuid4().hex, status="quoted",
                                name="Golden Kitchen", state_json=state.model_dump_json()))
        db.commit()
    return sid


@pytest.fixture
def client():
    c = TestClient(app)
    c.cookies.set(WORKSPACE_COOKIE, WORKSPACE)
    return c


def events(sid):
    with Session(get_engine()) as db:
        return [(e.actor, e.action, e.detail) for e in db.exec(select(Event).where(Event.submission_id == sid))]


def test_get_memo(client):
    sid = make_submission(quote())
    memo = client.get(f"/api/submissions/{sid}/memo").json()
    assert {"quote_expires_before_effective", "premium_far_below_expiring"} <= {f["code"] for f in memo["flags"]}
    assert memo["approved"] is False


def test_another_workspace_gets_a_404(client):
    sid = make_submission(quote())
    other = TestClient(app)
    other.cookies.set(WORKSPACE_COOKIE, "b" * 32)
    assert other.get(f"/api/submissions/{sid}/memo").status_code == 404
    assert other.post(f"/api/submissions/{sid}/memo", json={"note": "x"}).status_code == 404


def test_edit_note_and_dismiss_are_saved_and_audited(client):
    sid = make_submission(quote())
    flag = "quote_expires_before_effective:granite"
    memo = client.post(f"/api/submissions/{sid}/memo",
                       json={"note": " Called Granite. ", "dismissed": [flag, "made-up"]}).json()
    assert memo["note"] == "Called Granite." and memo["dismissed"] == [flag]
    assert client.get(f"/api/submissions/{sid}/memo").json()["dismissed"] == [flag]
    [(actor, action, detail)] = events(sid)
    assert (actor, action) == ("broker", "edited memo")
    assert "note" in detail and f"dismissed {flag}" in detail

    memo = client.post(f"/api/submissions/{sid}/memo", json={"dismissed": []}).json()
    assert memo["dismissed"] == [] and f"restored {flag}" in events(sid)[-1][2]


def test_no_change_logs_nothing(client):
    sid = make_submission(quote())
    client.post(f"/api/submissions/{sid}/memo", json={"note": "", "dismissed": []})
    assert events(sid) == []


def test_sign_off_needs_a_quote(client):
    sid = make_submission(quote(status="declined", premium=None))
    res = client.post(f"/api/submissions/{sid}/memo", json={"approve": True})
    assert res.status_code == 409 and "no carrier has quoted" in res.json()["error"]
    assert events(sid) == []


def test_sign_off_then_an_edit_withdraws_it(client):
    sid = make_submission(quote(), quote("prairie", premium=19_500, expires_on="03/01/2027"))
    memo = client.post(f"/api/submissions/{sid}/memo", json={"approve": True}).json()
    assert memo["approved"] and memo["approved_at"]
    assert events(sid)[-1][:2] == ("broker", "signed off memo")
    assert "recommends Prairie" in events(sid)[-1][2]

    memo = client.post(f"/api/submissions/{sid}/memo", json={"note": "changed my mind"}).json()
    assert not memo["approved"] and memo["approved_at"] is None
    assert [a for _, a, _ in events(sid)][-2:] == ["edited memo", "memo sign-off withdrawn"]


def test_bad_bodies_are_rejected(client):
    sid = make_submission(quote())
    assert client.post(f"/api/submissions/{sid}/memo", json={"note": "x" * 2001}).status_code == 422
    assert client.post(f"/api/submissions/{sid}/memo", json={"approved": True}).status_code == 422


def test_the_partial_renders_flags_and_controls():
    env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=True)
    memo = build_memo(kitchen(quote())).model_dump(mode="json")
    html = env.get_template("_memo.html").render(memo=memo, s={"id": "abc"})
    assert 'class="memo"' in html and 'data-id="abc"' in html
    assert 'data-sev="high"' in html and 'data-flag="quote_expires_before_effective:granite"' in html
    assert "Coverage gaps" in html and "Quote checks" in html and "Loss history" in html
    assert 'class="memo-rec"' in html and "Liquor liability" in html
    assert "/static/memo.js" in html
    assert env.get_template("_memo.html").render(memo=None, s={"id": "abc"}).strip() == ""
