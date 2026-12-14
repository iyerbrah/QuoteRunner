"""The owner gap-fill chat: starts from the documents, asks only what's missing."""

import json
from types import SimpleNamespace

from app import llm
from app.agent import owner_chat
from app.agent.intake import summary_message
from app.agent.workflow import Candidate, Source, SubmissionState, set_answer
from fakes import ext, run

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


# --- The live miss: third-party delivery was recorded as "Offers delivery: No" ---------------
SWIGGY = "yes we do delivery through swiggy-type apps, not our own drivers"


def at_delivery_question() -> SubmissionState:
    state = from_documents()
    state.conflicts.clear()
    set_answer(state, "num_employees", 12, DOC)
    state.owner_chat = owner_chat.start(state, "Lone Star Pizza")
    assert state.owner_chat.last_asked == "offers_delivery"
    return state


def test_the_delivery_question_asks_about_apps_too():
    ask = owner_chat.start(at_delivery_question(), "Lone Star Pizza").messages[0]["content"]
    assert "own drivers" in ask and "apps" in ask
    from app.agent.intake import EXTRACT_PROMPT, extraction_tool
    schema = extraction_tool()["function"]["parameters"]["properties"]["values"]["properties"]
    assert "apps" in schema["offers_delivery"]["description"]
    assert schema["delivery_method"]["enum"] == ["own drivers", "third-party apps", "both"]
    assert "delivery apps" in EXTRACT_PROMPT and "collecting orders themselves is not delivery" in EXTRACT_PROMPT


def test_third_party_delivery_is_recorded_as_yes_with_a_note(monkeypatch):
    state = at_delivery_question()
    run(monkeypatch, ext({"offers_delivery": True, "delivery_method": "third-party apps"}))
    reply, changes = owner_chat.reply(state, SWIGGY, session_id=None)
    assert state.answers["offers_delivery"] is True
    assert state.answers["delivery_method"] == "third-party apps"
    assert ("offers_delivery", None, True) in changes
    assert state.sources["delivery_method"][0].kind == "owner"
    assert "Offers delivery: Yes (through third-party apps)" in reply   # the recap the owner sees


def test_a_detail_the_owner_did_not_say_is_dropped(monkeypatch):
    state = at_delivery_question()
    # The model picks "own drivers", but the owner said the opposite.
    run(monkeypatch, ext({"offers_delivery": True, "delivery_method": "own drivers"}))
    reply, _ = owner_chat.reply(state, SWIGGY, session_id=None)
    assert state.answers["offers_delivery"] is True and "delivery_method" not in state.answers
    assert "Offers delivery: Yes\n" in reply


def test_a_plain_yes_records_no_detail(monkeypatch):
    state = at_delivery_question()
    run(monkeypatch, ext({"offers_delivery": True, "delivery_method": "third-party apps"}))
    owner_chat.reply(state, "yes we deliver", session_id=None)
    assert state.answers["offers_delivery"] is True and "delivery_method" not in state.answers


def test_an_unclear_yes_no_gets_a_follow_up_never_a_guess(monkeypatch):
    state = at_delivery_question()
    fake = run(monkeypatch, ext({"offers_delivery": False}, uncertain=["offers_delivery"]),
               ext({"offers_delivery": True}))
    reply, changes = owner_chat.reply(state, "only sometimes, it depends", session_id=None)
    assert "offers_delivery" not in state.answers and changes == []
    assert state.owner_chat.last_asked == "offers_delivery"
    assert "wasn't a clear yes or no" in fake.reply_calls[-1]["messages"][0]["content"]
    owner_chat.reply(state, "ok yes, we deliver on weekends", session_id=None)
    assert state.answers["offers_delivery"] is True


def test_still_unclear_after_two_tries_is_left_for_the_broker(monkeypatch):
    state = at_delivery_question()
    run(monkeypatch, ext(uncertain=["offers_delivery"]), ext({"offers_delivery": True}, uncertain=["offers_delivery"]))
    owner_chat.reply(state, "hmm", session_id=None)
    owner_chat.reply(state, "kind of?", session_id=None)
    assert "offers_delivery" not in state.answers and "offers_delivery" in state.unknown
