"""A document whose extraction failed is named to the broker, not silently turned into gaps."""

import uuid
from datetime import date
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app import llm
from app.agent.docs_intake import extract_packet
from app.agent.documents import parse
from app.main import app
from evals.packets import build_packets
from evals.reference_docs import ReferenceDocReader

PACKETS = build_packets(20)


def garbled_for(filename, reader):
    """The reference reader, except the model's output for one document is unreadable."""
    def chat(messages, tools=None, **kwargs):
        if tools and messages[-1]["content"].startswith(f"Document: {filename}\n"):
            return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(function=SimpleNamespace(
                name="record_facts_with_sources", arguments="{not json"))])
        return reader(messages, tools=tools, **kwargs)
    return chat


def test_an_unreadable_document_is_recorded_with_a_plain_message(monkeypatch):
    packet = next(p for p in PACKETS if p.has_loss_run)
    docs = [(uuid.uuid4().hex[:8], parse(name, data)) for name, data in packet.documents]
    loss_run = next(d for _, d in docs if d.kind == "loss_run")
    monkeypatch.setattr(llm, "chat", garbled_for(loss_run.filename, ReferenceDocReader(PACKETS)))
    state = extract_packet(docs, session_id="t", today=date(2026, 12, 10))
    assert state.document_errors == [{
        "document": loss_run.filename,
        "message": f"Couldn't read {loss_run.filename}. No facts were taken from it; "
                   "upload it again or enter the claims by hand."}]
    assert state.claims == [] and state.answers           # the other documents still count


def test_a_readable_packet_has_no_document_errors(monkeypatch):
    monkeypatch.setattr(llm, "chat", ReferenceDocReader(PACKETS))
    docs = [(uuid.uuid4().hex[:8], parse(name, data)) for name, data in PACKETS[0].documents]
    assert extract_packet(docs, session_id="t", today=date(2026, 12, 10)).document_errors == []


def test_the_review_json_and_audit_trail_name_the_document(monkeypatch):
    def unreadable(messages, tools=None, **kwargs):
        if tools:
            return SimpleNamespace(content=None, tool_calls=[])
        return SimpleNamespace(content="(next question)", tool_calls=None)
    monkeypatch.setattr(llm, "chat", unreadable)
    client = TestClient(app)
    res = client.post("/api/submissions", files=[("files", ("note.txt", b"Golden Kitchen, 12 staff", "text/plain"))])
    assert res.status_code == 200, res.text
    view = client.get(f"/api/submissions/{res.json()['id']}").json()
    assert view["document_errors"] == [{"document": "note.txt", "message": "Couldn't read note.txt. No facts were "
                                        "taken from it; upload it again or enter its values by hand."}]
    assert any(e["action"] == "couldn't read" and "note.txt" in e["detail"] for e in view["events"])
