"""
Carrier follow-ups: a carrier said "needs info", so someone has to answer before
that carrier is tried again.

    carrier returns needs_info ──> open()       one follow-up per carrier: its missing fields
                                                and a plain question, routed to the owner
                                                (facts about the business) or the broker
    owner or broker answers   ──> answer()      each value checked by the field's own validator,
                                                set with its source (owner message / broker)
    broker resubmits          ──> that carrier only, with the answered facts

After approval the application is frozen, except for the fields an open
follow-up asks for: those, and only those, may change (answerable()).
All code, no LLM.
"""

from typing import Optional

from app.agent.docs_intake import validate_any
from app.agent.intake import label
from app.agent.questions import INDUSTRY_QUESTIONS, PRIORITY
from app.agent.workflow import Source, SubmissionState, set_answer
from app.db import utc_now

OWNER_FACTS = set(PRIORITY) | {q.field for questions in INDUSTRY_QUESTIONS.values() for q in questions}


def asked_of(fields: list[str]) -> str:
    """Facts about the business go to the owner; anything else (or none we can name) to the broker."""
    return "owner" if fields and all(f in OWNER_FACTS for f in fields) else "broker"


def question_for(carrier_name: str, fields: list[str], missing_labels: list[str]) -> str:
    """'Harborline needs one more fact: the year the building was built.'"""
    names = [label(f).lower() for f in fields] or [m.lower() for m in missing_labels]
    if not names:
        return f"{carrier_name} needs more information before it can quote."
    if len(names) == 1:
        return f"{carrier_name} needs one more fact: {names[0]}."
    listed = ", ".join(names[:-1]) + f" and {names[-1]}"
    return f"{carrier_name} needs {len(names)} more facts: {listed}."


def open_followup(state: SubmissionState, result: dict) -> Optional[dict]:
    """Record a follow-up for a needs_info result (replacing an unanswered one for that carrier)."""
    if result.get("status") != "needs_info":
        return None
    fields = [f for f in result.get("missing_fields", []) if f]
    followup = {"carrier": result["carrier"], "fields": fields,
                "question": question_for(result["carrier_name"], fields, result.get("missing", [])),
                "asked": asked_of(fields), "answer": None, "source": None, "resolved": False,
                "at": utc_now().isoformat()}
    state.followups = [f for f in state.followups if f["carrier"] != result["carrier"] or f["resolved"]] + [followup]
    return followup


def current(state: SubmissionState, carrier: str) -> Optional[dict]:
    """The carrier's latest follow-up, answered or not."""
    mine = [f for f in state.followups if f["carrier"] == carrier]
    return mine[-1] if mine else None


def answerable(state: SubmissionState) -> set[str]:
    """The only fields that may change after approval: what an open follow-up asks for."""
    return {field for f in state.followups if not f["resolved"] for field in f["fields"]}


def clean(field: str, value):
    """The field's own validator; money may be written with $ and commas. Raises ValueError."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError(field)       # an empty box is not an answer
    try:
        return validate_any(field, value)
    except (ValueError, TypeError):
        if not isinstance(value, str):
            raise ValueError(field)
        try:
            return validate_any(field, value.replace(",", "").replace("$", "").strip())
        except (ValueError, TypeError):
            raise ValueError(field) from None


def answer(state: SubmissionState, carrier: str, values: dict, actor: str,
           note: str = "") -> list[tuple[str, object, object]]:
    """Answer a carrier's open follow-up. Every field it asks for must be given and valid, or
    nothing changes (ValueError names the first bad field). Returns [(field, old, new)]."""
    followup = current(state, carrier)
    if followup is None or followup["resolved"] or not followup["fields"]:
        raise LookupError(carrier)
    if actor == "owner" and followup["asked"] != "owner":
        raise PermissionError(carrier)
    cleaned = {field: clean(field, values.get(field)) for field in followup["fields"]}
    words = "; ".join(f"{label(f)}: {values.get(f)}" for f in followup["fields"])
    if actor == "owner":
        source = owner_source(state, followup["question"], words)
    else:
        source = Source(kind="broker", note=note or f"Answered {followup['question']}")
    changes = []
    for field, value in cleaned.items():
        old = state.answers.get(field)
        set_answer(state, field, value, source)
        changes.append((field, old, value))
    followup.update(answer=cleaned, source=source.model_dump(mode="json"), resolved=True,
                    answered_at=utc_now().isoformat())
    return changes


def owner_source(state: SubmissionState, question: str, words: str) -> Source:
    """An owner's answer is cited like any owner message: it goes into the owner's chat, after
    the carrier's question, and the source points at that message."""
    chat = state.owner_chat
    if chat is None:
        return Source(kind="owner", quote=words[:300], note=question)
    chat.messages.append({"role": "assistant", "content": question})
    chat.messages.append({"role": "user", "content": words})
    number = sum(m["role"] == "user" for m in chat.messages)
    return Source(kind="owner", message=number, quote=words[:300], note=question)


def ready_to_resubmit(state: SubmissionState, carrier: str) -> bool:
    """Answered and not yet sent again."""
    followup = current(state, carrier)
    return bool(followup and followup["resolved"] and not followup.get("resubmitted_at"))
