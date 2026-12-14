"""The owner-chat eval cases load, start at the right question, and score right, with the model faked."""

import json

import pytest

from evals import run as runner
from evals.personas import CHAT_CASES, FOLLOW_UP
from evals.score import score_case
from fakes import ext, run


@pytest.fixture(autouse=True)
def temp_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "REPORTS_DIR", tmp_path / "reports")


def good_extraction(case) -> dict:
    """What a model that gets the case right would return."""
    if case.expect == FOLLOW_UP:
        guess = 2 if case.field == "num_employees" else False
        return ext({case.field: guess}, uncertain=[case.field])
    return ext({case.field: case.expect, **case.expect_details})


def test_there_are_eleven_cases_or_more_with_the_live_miss():
    assert len(CHAT_CASES) >= 11 and len({c.id for c in CHAT_CASES}) == len(CHAT_CASES)
    swiggy = next(c for c in CHAT_CASES if c.id == "delivery-swiggy")
    assert swiggy.expect is True and swiggy.expect_details == {"delivery_method": "third-party apps"}
    assert sum(c.expect == FOLLOW_UP for c in CHAT_CASES) >= 3


@pytest.mark.parametrize("case", CHAT_CASES, ids=lambda c: c.id)
def test_each_case_starts_at_its_question(case):
    state = runner.case_state(case)
    assert state.last_asked == case.field and case.field not in state.answers
    from app.agent.questions import next_question
    assert next_question(state.answers, state.unknown).field == case.field


@pytest.mark.parametrize("case", CHAT_CASES, ids=lambda c: c.id)
def test_a_right_answer_passes(case, monkeypatch):
    run(monkeypatch, good_extraction(case))
    state = runner.case_state(case)
    runner.handle_message(state, case.says)
    result = score_case(case, state)
    assert result["passed"], result


def test_the_live_miss_fails_the_case(monkeypatch):
    case = next(c for c in CHAT_CASES if c.id == "delivery-swiggy")
    run(monkeypatch, ext({"offers_delivery": False}))          # what the live model did
    state = runner.case_state(case)
    runner.handle_message(state, case.says)
    result = score_case(case, state)
    assert not result["passed"] and "recorded False" in result["problem"]


def test_a_guess_on_a_follow_up_case_fails(monkeypatch):
    case = next(c for c in CHAT_CASES if c.id == "alcohol-byob")
    run(monkeypatch, ext({"serves_alcohol": False}))           # picked one instead of asking
    state = runner.case_state(case)
    runner.handle_message(state, case.says)
    result = score_case(case, state)
    assert not result["passed"] and "instead of asking" in result["problem"]


def test_cases_flag_runs_only_the_cases_and_writes_a_report(monkeypatch, tmp_path):
    run(monkeypatch, *[good_extraction(c) for c in CHAT_CASES if c.id in ("delivery-swiggy", "alcohol-byob")])
    report = runner.main(["--cases", "--case", "delivery-swiggy", "--case", "alcohol-byob", "--workers", "1"])
    assert report["summary"]["cases"] == 2 and report["summary"]["passed"] == 2
    saved = json.loads((tmp_path / "reports" / "owner-cases-1.json").read_text())
    assert [r["case"] for r in saved["results"]] == ["delivery-swiggy", "alcohol-byob"]
    assert all(r["reply"] for r in saved["results"])
