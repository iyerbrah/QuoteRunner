"""
The owner gap-fill chat: the original intake chat, started from what the
documents already gave us, so the owner is asked only for what's missing.

  start(submission state)        -> a chat pre-filled with the documents' answers;
                                    its first question is written in code (no LLM call)
  reply(submission state, text)  -> the usual intake turn (extract, validate, ask next),
                                    then every new or changed answer is copied back to
                                    the submission with the source "owner chat, message N"

A field the documents disagree on is asked too: the owner knows this year's
headcount better than last year's dec page. The broker still approves it.
"""

from typing import Optional

from app.agent.intake import IntakeState, handle_message
from app.agent.questions import PRIORITY, applicable_industry_questions, next_question
from app.agent.workflow import Source, SubmissionState, owner_gaps, set_answer

OWNER_DONE = ("Thanks, that's everything. I've sent your answers to your broker, who will review the "
              "application before it goes to any insurer.")


def owner_fields(answers: dict) -> list[str]:
    return PRIORITY + [q.field for q in applicable_industry_questions(answers)]


def owner_questions(state: SubmissionState) -> list[str]:
    """What the owner would be asked: missing facts, then facts the documents disagree on."""
    fields = owner_fields(state.answers)
    return owner_gaps(state) + [f for f in state.conflicts if f in fields]


def start(state: SubmissionState, business: str) -> Optional[IntakeState]:
    """A chat holding the documents' answers, asking the first open question. None if nothing to ask."""
    if not owner_questions(state):
        return None
    fields = owner_fields(state.answers)
    # The owner confirms only what they're asked; the broker checks the documents' values.
    from_documents = {f: state.answers[f] for f in fields if f in state.answers}
    chat = IntakeState(answers=from_documents, unknown=[f for f in state.unknown if f in fields],
                       done_message=OWNER_DONE, not_in_summary=list(from_documents))
    question = next_question(chat.answers, chat.unknown)
    count = len(owner_questions(state))
    greeting = (f"Hi! Your broker is preparing the insurance application for {business}. "
                f"We've read the documents you sent and need {count} more "
                f"{'answer' if count == 1 else 'answers'} from you. If you don't know one, just say so.\n\n"
                f"{question.ask}")
    chat.status, chat.last_asked = "collecting", question.field
    chat.messages.append({"role": "assistant", "content": greeting})
    return chat


def reply(state: SubmissionState, text: str, session_id: Optional[str]) -> tuple[str, list[tuple]]:
    """One owner message. Updates both states; returns the reply and [(field, old, new)] changes."""
    chat = state.owner_chat
    answer = handle_message(chat, text, session_id=session_id)
    message_number = sum(m["role"] == "user" for m in chat.messages)
    changes = []
    for field, value in chat.answers.items():
        current = state.answers.get(field)
        if field in state.conflicts or current != value or type(current) is not type(value):
            old = current if field in state.answers else None
            set_answer(state, field, value, Source(kind="owner", message=message_number, quote=text[:300]))
            changes.append((field, old, value))
    for field, value in chat.details.items():   # e.g. delivery_method: "third-party apps"
        if state.answers.get(field) != value:
            old = state.answers.get(field)
            set_answer(state, field, value, Source(kind="owner", message=message_number, quote=text[:300]))
            changes.append((field, old, value))
    for field in chat.unknown:
        if field not in state.answers and field not in state.unknown:
            state.unknown.append(field)
            state.conflicts.pop(field, None)
            changes.append((field, None, "unknown"))
    state.owner_done = chat.status == "done"
    return answer, changes
