"""/ops and request tracing: every request is traced with its LLM calls, and the
public page shows metadata only."""

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import db, main
from app.db import LLMCall, Trace
from fakes import ext, run

client = TestClient(main.app)
SECRET = "Lone Star Roofing of Galveston"


def traces() -> list[Trace]:
    with Session(db.get_engine()) as s:
        return list(s.exec(select(Trace)))


def test_each_request_is_traced_with_its_route_pattern_and_llm_calls(monkeypatch):
    run(monkeypatch, ext({"business_name": SECRET}))
    res = client.post("/api/chat", json={"message": f"we are {SECRET}"})
    assert res.status_code == 200
    [trace] = [t for t in traces() if t.route == "/api/chat"]
    assert trace.id == res.headers["X-Trace-Id"]
    assert trace.status_code == 200 and trace.latency_ms >= 0 and trace.workspace_id
    # The fake LLM doesn't log, so log one call the way llm.chat would, inside this trace
    with Session(db.get_engine()) as s:
        s.add(LLMCall(trace_id=trace.id, role="agent", model="gpt-6-luna", purpose="extract",
                      input_tokens=1234, output_tokens=56, cost_usd=0.0002, success=True))
        s.commit()
    page = client.get("/ops").text
    assert "/api/chat" in page and "extract" in page and "1,234" in page


def test_ops_never_shows_what_people_typed(monkeypatch):
    run(monkeypatch, ext({"business_name": SECRET}))
    client.post("/api/chat", json={"message": f"we are {SECRET}"})
    assert SECRET not in client.get("/ops").text


def test_static_files_and_health_checks_are_not_traced():
    client.get("/static/qr.css")
    client.get("/healthz")
    assert traces() == []


def test_errors_only_filter():
    client.get("/evals/runs/999/1")                       # a 404, not a server error
    row = '<span class="mono">GET /evals/runs/{run_id}/{persona_id}</span>'
    assert row in client.get("/ops").text
    assert row not in client.get("/ops?errors=true").text
