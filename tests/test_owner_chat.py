"""The owner gap-fill chat: starts from the documents, asks only what's missing."""

import json
from types import SimpleNamespace

from app import llm
from app.agent import owner_chat
from app.agent.intake import summary_message
from app.agent.workflow import Candidate, Source, SubmissionState, set_answer

DOC = Source(kind="document", document_name="a.eml", document_kind="Email", quote="...")


def from_documents() -> SubmissionState:
    state = SubmissionState()
    for field, value in {"description": "pizza place", "industry_category": "restaurant", "state": "TX",
                         "annual_revenue_usd": 900_000, "num_vehicles": 0, "prior_claims_3yr": 0,
                         "years_in_business": 4, "business_name": "Lone Star Pizza", "seating_capacity": 40,
                         "serves_alcohol": False, "has_deep_fryers": True}.items():
        set_answer(state, field, value, DOC)
    state.conflicts["num_employees"] = [Candidate(value=12, sources=[DOC]), Candidate(value=10, sources=[DOC])]
    return state


def test_asks_only_for_gaps_and_disputed_facts_without_an_llm_call(monkeypatch):
    monkeypatch.setattr(llm, "chat", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no LLM call")))
    state = from_documents()
    assert owner_chat.owner_questions(state) == ["offers_delivery", "num_employees"]
    chat = owner_chat.start(state, "Lone Star Pizza")
    assert chat.last_asked == "num_employees"     # PRIORITY order: employees come first
    assert "2 more answers" in chat.messages[0]["content"]


def test_the_summary_shows_the_owner_only_what_they_were_asked():
    state = from_documents()
    chat = owner_chat.start(state, "Lone Star Pizza")
    chat.answers.update(num_employees=12, offers_delivery=False)
    summary = summary_message(chat, [])
    assert "Employees: 12" in summary and "Offers delivery: No" in summary
    assert "Annual revenue" not in summary and "Business name" not in summary


def test_no_chat_when_the_documents_covered_everything():
    state = from_documents()
    state.conflicts.clear()
    set_answer(state, "num_employees", 12, DOC)
    set_answer(state, "offers_delivery", False, DOC)
    assert owner_chat.start(state, "Lone Star Pizza") is None


def test_answers_flow_back_with_the_owner_as_source(monkeypatch):
    state = from_documents()
    state.owner_chat = owner_chat.start(state, "Lone Star Pizza")

    def fake(messages, tools=None, **kwargs):
        if tools:
            return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(function=SimpleNamespace(
                name="record_facts", arguments=json.dumps({"values": {"num_employees": 12}})))])
        return SimpleNamespace(content="Do you deliver?", tool_calls=None)
    monkeypatch.setattr(llm, "chat", fake)
    reply, changes = owner_chat.reply(state, "we have 12 people", session_id=None)
    assert changes == [("num_employees", None, 12)]
    assert "num_employees" not in state.conflicts
    assert state.sources["num_employees"][0].kind == "owner" and state.sources["num_employees"][0].message == 1
