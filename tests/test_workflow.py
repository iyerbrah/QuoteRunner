"""Submission state: sources, gaps, the approval gate and the audit trail."""

from sqlmodel import Session, select

from app import db
from app.agent.questions import BROKER_REQUIRED
from app.agent.workflow import (Candidate, Source, SubmissionState, approval_blockers, derived_status, log_event,
                                set_answer, submit_allowed)

DOC = Source(kind="document", document_name="Email (a.eml)", page=1, quote="12 EE")
DEC = Source(kind="document", document_name="Prior policy (b.pdf)", page=1, quote="Employees: 12")


def complete_state() -> SubmissionState:
    state = SubmissionState()
    answers = {"description": "roofing contractor", "industry_category": "other", "state": "TX",
               "num_employees": 12, "annual_revenue_usd": 900_000, "num_vehicles": 2, "prior_claims_3yr": 0,
               "years_in_business": 5, "business_name": "Acme", "effective_date": "2027-02-01",
               "limit_per_occurrence": 1_000_000, "limit_aggregate": 2_000_000, "deductible": 1000}
    for field, value in answers.items():
        set_answer(state, field, value, DOC)
    return state


def test_the_same_value_from_two_documents_keeps_both_sources():
    state = SubmissionState()
    set_answer(state, "num_employees", 12, DOC)
    set_answer(state, "num_employees", 12, DEC)
    assert [s.document_name for s in state.sources["num_employees"]] == ["Email (a.eml)", "Prior policy (b.pdf)"]
    set_answer(state, "num_employees", 14, Source(kind="broker"))
    assert state.answers["num_employees"] == 14 and [s.kind for s in state.sources["num_employees"]] == ["broker"]


def test_a_complete_application_is_ready_for_review():
    state = complete_state()
    assert approval_blockers(state) == []
    assert derived_status(state, "intake") == "ready_for_review"


def test_conflicts_and_gaps_block_approval():
    state = complete_state()
    state.answers.pop("num_employees")
    state.conflicts["num_employees"] = [Candidate(value=12, sources=[DOC]), Candidate(value=10, sources=[DEC])]
    state.answers.pop("deductible")
    state.answers.pop("num_vehicles")
    blockers = approval_blockers(state)
    assert any("employees (the documents disagree)" in b for b in blockers)
    assert any("Set deductible" in b for b in blockers)
    assert any("Missing business vehicles" in b for b in blockers)
    assert derived_status(state, "ready_for_review") == "needs_info"


def test_a_gap_marked_unknown_no_longer_blocks():
    state = complete_state()
    state.answers.pop("num_vehicles")
    state.unknown.append("num_vehicles")
    assert approval_blockers(state) == []


def test_broker_fields_are_the_coverage_requested():
    assert set(BROKER_REQUIRED) == {"effective_date", "limit_per_occurrence", "limit_aggregate", "deductible"}


def test_nothing_reaches_a_carrier_without_approval():
    state = complete_state()
    assert not submit_allowed(state, "ready_for_review")
    state.approved = True
    assert submit_allowed(state, "approved")
    assert not submit_allowed(state, "submitting")      # already running


def test_events_are_appended_with_formatted_values():
    with Session(db.get_engine()) as session:
        log_event(session, "s1", "broker", "edited", "annual_revenue_usd", old=900_000, new=1_200_000)
        session.commit()
        event = session.exec(select(db.Event)).one()
    assert (event.actor, event.old, event.new) == ("broker", "$900,000", "$1,200,000")
