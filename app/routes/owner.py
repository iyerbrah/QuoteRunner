"""
The owner chat: the intake agent talking to a business owner.

  GET  /                                     the chat page (replaced by the broker desk in this rebuild)
  POST /api/chat                             an owner message in; reply + form state out
  GET  /api/sessions/{id}/application.json   the finished application (once done)
  POST /api/sessions/{id}/quotes             submit it to the carriers, get quotes back
  GET  /how-it-works                         how the agent works, with the latest eval numbers
"""

import logging
import uuid
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from app import config, eval_reports
from app.agent import submit
from app.agent.intake import (GREETING, IntakeState, belongs_to_business, build_submission,
                              format_value, handle_message, label, new_state, validate_field)
from app.agent.questions import PRIORITY, applicable_industry_questions
from app.agent.rules import recommend_coverage, risk_flags
from app.db import ChatSession, get_engine, utc_now
from app.llm import BudgetExceeded
from app.web import error, rate_limited, templates

log = logging.getLogger("quoterunner")
router = APIRouter()

EXAMPLES = [
    {"label": "Roofing crew in Texas",
     "message": "hey we're a roofing crew out of Houston TX, about 8 guys and 3 trucks, been at it 6 years"},
    {"label": "Daycare in Florida",
     "message": "I run a home daycare in Orlando, Florida with 4 staff. We're licensed for 40 kids."},
    {"label": "Restaurant with a bar",
     "message": "We own a Mexican restaurant with a full bar in Austin, Texas. 22 employees, "
                "around $1.8M in sales last year."},
]


# ---------------------------------------------------------------------------
# What the right-hand panel shows
# ---------------------------------------------------------------------------
def form_view(state: IntakeState) -> dict:
    """The form state the page needs: every field with its status, progress, coverage, flags."""
    a = state.answers
    fields = []
    for field in PRIORITY + [q.field for q in applicable_industry_questions(a)]:
        if field in a:
            status, value = "filled", format_value(field, a[field])
        elif field in state.pending:
            status, value = "checking", format_value(field, state.pending[field])
        elif field in state.unknown:
            status, value = "unknown", "Not known"
        else:
            status, value = "open", ""
        fields.append({"field": field, "label": label(field), "value": value, "status": status})

    answered = sum(f["status"] in ("filled", "unknown") for f in fields)
    return {
        "status": state.status,
        "progress": round(100 * answered / len(fields)),
        "fields": fields,
        "coverage": [r.model_dump() for r in recommend_coverage(a)],
        "flags": risk_flags(a),
        "questions_asked": state.questions_asked,
    }



def latest_summary() -> tuple[Optional[dict], Optional[str]]:
    """Headline numbers and date of the latest full eval run, if there is one."""
    report = eval_reports.latest_full_run(eval_reports.all_reports())
    return (report["summary"], report.get("created_at", "")) if report else (None, None)


@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request, "index.html", {
        "greeting": GREETING, "examples": EXAMPLES, "proof": latest_summary()[0],
        "quotes": (eval_reports.latest_quotes_report() or {}).get("summary"),
        "max_chars": config.MAX_MESSAGE_CHARS, "initial_form": form_view(new_state()),
    })


@router.get("/how-it-works", response_class=HTMLResponse)
def how_it_works(request: Request):
    summary, created_at = latest_summary()
    return templates.TemplateResponse(request, "how_it_works.html", {
        "active": "how", "summary": summary, "created_at": created_at,
        "quotes": (eval_reports.latest_quotes_report() or {}).get("summary"),
    })


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    session_id: Optional[str] = None  # None on the first message
    message: str = Field(min_length=1, max_length=config.MAX_MESSAGE_CHARS)


@router.post("/api/chat")
def chat(body: ChatRequest, request: Request):
    # request.client.host is the real visitor IP once uvicorn runs with
    # --proxy-headers behind nginx (Step 6).
    if rate_limited(request):
        return error(429, "You're sending messages too quickly. Please wait a minute and try again.")

    with Session(get_engine()) as db:
        row = db.get(ChatSession, body.session_id) if body.session_id else None
        if body.session_id and row is None:
            return error(404, "This conversation has expired. Please start over.")
        state = IntakeState.model_validate_json(row.state_json) if row else new_state()
        session_id = row.id if row else uuid.uuid4().hex

        customer_messages = sum(m["role"] == "user" for m in state.messages)
        if customer_messages >= config.MAX_MESSAGES_PER_SESSION:
            return error(429, "This conversation has reached its message limit. Please start over.")

        try:
            reply = handle_message(state, body.message, session_id=session_id)
        except BudgetExceeded as e:
            log.warning("Budget exceeded for session %s: %s", session_id, e)
            return error(503, "This demo has reached its spending limit for now. Please try again later.")
        except Exception:
            # Nothing is saved, so the conversation stays as it was before this message.
            log.exception("Agent failed for session %s", session_id)
            return error(502, "Sorry, something went wrong on our side. Please send that again.")

        row = row or ChatSession(id=session_id, state_json="")
        row.state_json = state.model_dump_json()
        row.updated_at = utc_now()
        db.add(row)
        db.commit()

    return {"session_id": session_id, "reply": reply, "form": form_view(state)}


@router.get("/api/sessions/{session_id}/application.json")
def download_application(session_id: str):
    with Session(get_engine()) as db:
        row = db.get(ChatSession, session_id)
    if row is None:
        return error(404, "No such conversation.")
    state = IntakeState.model_validate_json(row.state_json)
    if state.status != "done":
        return error(409, "The application isn't finished yet.")
    return Response(build_submission(state).model_dump_json(indent=2), media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="application.json"'})


class QuotesRequest(BaseModel):
    # Facts a carrier asked for that the customer has now looked up, e.g.
    # {"annual_revenue_usd": "900000"}. Checked by the same validation as the chat.
    answers: dict[str, str] = {}


def clean_number(text: str) -> str:
    return text.replace(",", "").replace("$", "").strip()


@router.post("/api/sessions/{session_id}/quotes")
def get_quotes(session_id: str, request: Request, body: Optional[QuotesRequest] = None):
    """The submission agent: take the finished application to every carrier portal."""
    if rate_limited(request):
        return error(429, "You're sending requests too quickly. Please wait a minute and try again.")
    with Session(get_engine()) as db:
        row = db.get(ChatSession, session_id)
        if row is None:
            return error(404, "This conversation has expired. Please start over.")
        state = IntakeState.model_validate_json(row.state_json)
        if state.status != "done":
            return error(409, "Finish and approve the application first.")
        for field, text in (body.answers if body else {}).items():
            if not belongs_to_business(field, state.answers):
                return error(422, "That isn't a question on this application.")
            try:
                try:
                    state.answers[field] = validate_field(field, text, state.answers)
                except ValueError:  # "900,000" or "$900000" for a number
                    state.answers[field] = validate_field(field, clean_number(text), state.answers)
            except ValueError:
                return error(422, f"That doesn't look like a valid {label(field).lower()}. Try again.")
            state.unknown = [f for f in state.unknown if f != field]
        try:
            results = submit.get_quotes(state, session_id=session_id)
        except BudgetExceeded as e:
            log.warning("Budget exceeded for quotes in session %s: %s", session_id, e)
            return error(503, "This demo has reached its spending limit for now. Please try again later.")
        except Exception:
            log.exception("Quotes failed for session %s", session_id)
            return error(502, "Couldn't reach the carriers just now. Please try again.")
        state.quotes = [r.model_dump() for r in results]
        row.state_json = state.model_dump_json()
        row.updated_at = utc_now()
        db.add(row)
        db.commit()
    return {"quotes": state.quotes, "form": form_view(state)}  # the form may have new answers


