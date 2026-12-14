"""
The broker desk: submissions from documents, reviewed and approved by a broker.

  GET  /  (and /queue)                         the broker desk: samples, upload, submissions, numbers
  POST /api/submissions                        a sample or up to 3 files in -> a cited application
  GET  /submissions/{id}                       review: every value with its source, conflicts, gaps, audit trail
  GET  /api/submissions/{id}                   the same, as JSON (the page refreshes from it)
  POST /api/submissions/{id}/fields/{field}    broker edits a value, or marks it unknown
  POST /api/submissions/{id}/conflicts/{field} broker picks one of the documents' values
  POST /api/submissions/{id}/approve           the approval gate; appetite picks the carriers
  POST /api/submissions/{id}/carriers          broker changes the carriers or the retry deductible
  POST /api/submissions/{id}/submit            submit to the chosen carriers (in the background)
  GET  /submissions/{id}/application.pdf       the ACORD 125-style application
  GET  /submissions/{id}/compare               the quotes side by side (also .csv and .pdf)
  GET  /owner/{token}                          the owner's gap-fill chat (a link the broker sends)
  POST /api/owner/{token}/messages             an owner message in, a reply out
  POST /api/submissions/{id}/followups/{slug}  broker answers a carrier's question (needs_info)
  POST /api/owner/{token}/followups/{slug}     the owner answers a carrier's question about the business
  POST /api/submissions/{id}/carriers/{slug}/resubmit   send one carrier the answered question

Submissions belong to the visitor's workspace (a cookie); another workspace gets a 404.
The owner link works without the cookie: the token is the key.
"""

import json
import logging
import secrets
import threading
import uuid
from datetime import timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, select

from app import config, llm, tracing
from app.agent import appetite, followups, outputs, owner_chat, run_feed, submit_browser
from app.agent.docs_intake import extract_packet, validate_any
from app.agent.documents import KIND_LABELS, DocumentError, ParsedDocument, parse
from app.agent.intake import find_question, format_value, label
from app.agent.questions import (ACORD_QUESTIONS, BROKER_REQUIRED, DETAILS, PRIORITY,
                                 applicable_industry_questions, industry_categories)
from app.agent.schema import US_STATES
from app.agent.workflow import (SENT_STATUSES, Source, SubmissionState, applicable_fields, approval_blockers,
                                derived_status, log_event, set_answer, submit_allowed)
from app.carriers import CARRIERS
from app.db import BrokerSubmission, Document, Event, get_engine, utc_now
from app.llm import BudgetExceeded
from app.web import HERE, error, not_found, rate_limited, templates, workspace_id

log = logging.getLogger("quoterunner")
router = APIRouter()

SAMPLES = json.loads((HERE / "samples" / "samples.json").read_text())
SAMPLES_BY_ID = {s["id"]: s for s in SAMPLES}
ACCEPTED = (".pdf", ".eml", ".txt")

SECTIONS = [
    ("Business", ["business_name", "description", "industry_category", "state", "mailing_address", "fein",
                  "num_employees", "annual_revenue_usd", "num_vehicles", "years_in_business"]),
    ("Operations", None),   # this industry's questions
    ("Coverage requested", BROKER_REQUIRED),
    ("Prior insurance", ["prior_carrier", "expiring_policy_number", "expiring_premium"]),
    ("Loss history", ["prior_claims_3yr", "total_incurred_3yr", "open_claims"]),
]


def llm_session(submission_id: str) -> str:
    """LLM calls for a submission share one id, so the per-submission spend cap covers them all."""
    return f"sub-{submission_id}"


# ---------------------------------------------------------------------------
# Loading and saving
# ---------------------------------------------------------------------------
def load(db: Session, request: Request, submission_id: str) -> Optional[BrokerSubmission]:
    row = db.get(BrokerSubmission, submission_id)
    if row is None or row.workspace_id != workspace_id(request):
        return None
    request.state.submission_id = submission_id   # ties the request's trace to the submission
    tracing.submission_id.set(submission_id)
    if row.status == "submitting" and utc_now() - _aware(row.updated_at) > STALE_AFTER:
        # The run was cut off (a restart): say so instead of spinning forever.
        row.status = "error"
        log_event(db, row.id, "agent", "submission interrupted", new="error",
                  detail="The submission run stopped before finishing. Submit again.")
        db.add(row)
        db.commit()
        db.refresh(row)
    return row


def _aware(at):
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def state_of(row: BrokerSubmission) -> SubmissionState:
    return SubmissionState.model_validate_json(row.state_json)


def save(db: Session, row: BrokerSubmission, state: SubmissionState) -> None:
    row.status = derived_status(state, row.status)
    row.name = state.answers.get("business_name") or row.name
    row.state_json = state.model_dump_json()
    row.updated_at = utc_now()
    db.add(row)


def documents_of(db: Session, submission_id: str) -> list[Document]:
    return list(db.exec(select(Document).where(Document.submission_id == submission_id)
                        .order_by(Document.created_at, Document.filename)))


# ---------------------------------------------------------------------------
# What the review page shows
# ---------------------------------------------------------------------------
def input_for(field: str) -> dict:
    """How the broker edits this field."""
    if field == "state":
        return {"type": "choice", "choices": [[code, name] for code, name in sorted(US_STATES.items())]}
    if field == "industry_category":
        return {"type": "choice", "choices": [[c, c.title()] for c in industry_categories()]}
    q = find_question(field)
    kind = q.type if q else "text"
    if kind == "text" and field in PRIORITY and field not in ("description", "business_name"):
        kind = "int"
    if kind == "choice":
        return {"type": "choice", "choices": [[c, c.title()] for c in q.choices]}
    return {"type": kind}


def source_view(source: Source) -> dict:
    return {"kind": source.kind, "short": source.short(), "document_id": source.document_id,
            "document_name": source.document_name,
            "start": source.start, "end": source.end, "quote": source.quote, "note": source.note}


def field_view(state: SubmissionState, field: str) -> dict:
    view = {"field": field, "label": label(field), "input": input_for(field),
            "sources": [source_view(s) for s in state.sources.get(field, [])]}
    if field in state.conflicts:
        view.update(status="conflict", value="", candidates=[
            {"value": format_value(field, c.value), "sources": [source_view(s) for s in c.sources]}
            for c in state.conflicts[field]])
    elif field in state.answers:
        raw = state.answers[field]
        view.update(status="filled", value=format_value(field, raw), raw=raw)
    elif field in state.unknown:
        view.update(status="unknown", value="Not known")
    else:
        view.update(status="gap", value="Missing")
    return view


def submission_view(row: BrokerSubmission, state: SubmissionState, docs: list[Document],
                    events: list[Event]) -> dict:
    shown = set(applicable_fields(state.answers)) | set(ACORD_QUESTIONS)
    sections = []
    for title, fields in SECTIONS:
        if fields is None:
            fields = [q.field for q in applicable_industry_questions(state.answers)]
            # A detail the owner gave (e.g. who delivers) sits right under its yes/no question.
            fields = [g for f in fields for g in [f] + [d.field for d in DETAILS.values()
                                                       if d.parent == f and d.field in state.answers]]
            shown = shown | {d for d in DETAILS if d in state.answers}
        rows = [field_view(state, f) for f in fields if f in shown]
        if rows:
            sections.append({"title": title, "fields": rows})
    blockers = approval_blockers(state)
    return {
        "id": row.id, "name": row.name, "status": row.status, "sample": row.sample,
        "created_at": row.created_at.isoformat(), "approved": state.approved,
        "sections": sections,
        "claims": [{**c.model_dump(exclude={"source"}), "source": source_view(c.source),
                    "incurred": f"${c.incurred_usd:,}"} for c in state.claims],
        "dropped": [d.model_dump() for d in state.dropped],
        "blockers": blockers,
        "carriers": carriers_view(state),
        "retry_deductible_max": state.retry_deductible_max,
        "can_submit": submit_allowed(state, row.status) and row.status != "submitting",
        "metrics": outputs.submission_metrics(state, llm.session_cost(llm_session(row.id))),
        "quoted": sum(q["status"] == "quoted" for q in state.quotes),
        "counts": {"conflicts": len(state.conflicts),
                   "gaps": sum(f["status"] == "gap" for s in sections for f in s["fields"]),
                   "cited": sum(f["status"] == "filled" for s in sections for f in s["fields"])},
        "followups": followups_view(state),
        "document_errors": [{"document": e.get("document", ""), "message": e.get("message", "")}
                            for e in state.document_errors],
        "owner": {"url": f"/owner/{row.owner_token}" if state.owner_chat else None,
                  "done": state.owner_done,
                  "questions": [label(f) for f in owner_chat.owner_questions(state)]},
        "documents": [{"id": d.id, "name": d.filename, "kind": d.kind, "kind_label": KIND_LABELS[d.kind],
                       "text": d.text, "page_starts": json.loads(d.page_starts_json)} for d in docs],
        "events": [{"at": e.created_at.isoformat(), "actor": e.actor, "action": e.action,
                    "field": label(e.field) if e.field else None, "old": e.old, "new": e.new,
                    "detail": e.detail} for e in events],
    }


def followups_view(state: SubmissionState, owner: bool = False) -> list[dict]:
    """Carriers' questions, newest per carrier, for _followup.html. owner=True: only the owner's."""
    out = []
    for slug in dict.fromkeys(f["carrier"] for f in state.followups):
        f = followups.current(state, slug)
        if owner and f["asked"] != "owner":
            continue
        answer = f.get("answer") or {}
        carrier = CARRIERS.get(slug)
        out.append({
            "carrier": slug, "carrier_name": carrier.name if carrier else slug, "question": f["question"],
            "asked": f["asked"], "resolved": f["resolved"], "resubmitted": bool(f.get("resubmitted_at")),
            "fields": [{"field": name, "label": label(name), "input": input_for(name),
                        "value": format_value(name, answer[name]) if name in answer else ""}
                       for name in f["fields"]],
            "answer_text": "; ".join(f"{label(k)}: {format_value(k, v)}" for k, v in answer.items()),
            "source": Source.model_validate(f["source"]).short() if f.get("source") else ""})
    return out


def carriers_view(state: SubmissionState) -> list[dict]:
    quotes = {q["carrier"]: q for q in state.quotes}
    return [{"slug": slug, "name": c.name, "kind": c.kind, "guide": c.appetite_summary,
             "decision": state.appetite.get(slug, {}).get("decision"),
             "reasons": state.appetite.get(slug, {}).get("reasons", []),
             "chosen": slug in state.carriers, "result": quotes.get(slug)} for slug, c in CARRIERS.items()]


def events_of(db: Session, submission_id: str) -> list[Event]:
    return list(db.exec(select(Event).where(Event.submission_id == submission_id)
                        .order_by(Event.created_at.desc(), Event.id.desc())))


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------
BASELINE = HERE.parent / "evals" / "reports" / "manual-baseline.json"


def manual_baseline() -> Optional[dict]:
    """The measured time to do a submission by hand (recorded by a person, see the README)."""
    return json.loads(BASELINE.read_text()) if BASELINE.is_file() else None


@router.get("/", response_class=HTMLResponse)
@router.get("/queue", response_class=HTMLResponse)
def queue(request: Request):
    """The broker desk: samples, upload, this workspace's submissions and its numbers."""
    with Session(get_engine()) as db:
        rows = list(db.exec(select(BrokerSubmission).where(BrokerSubmission.workspace_id == workspace_id(request))
                            .order_by(BrokerSubmission.created_at.desc())))
    per = [outputs.submission_metrics(state_of(r), llm.session_cost(llm_session(r.id))) for r in rows]
    baseline = manual_baseline()
    return templates.TemplateResponse(request, "queue.html", {
        "active": "queue", "home": request.url.path == "/", "rows": list(zip(rows, per)), "samples": SAMPLES,
        "max_files": config.MAX_UPLOAD_FILES, "max_mb": config.MAX_UPLOAD_BYTES // (1024 * 1024),
        "desk": outputs.desk_metrics(per, baseline), "baseline": baseline})


@router.get("/submissions/{submission_id}", response_class=HTMLResponse)
def review(submission_id: str, request: Request):
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return not_found(request, "No such submission in this workspace.")
        view = submission_view(row, state_of(row), documents_of(db, row.id), events_of(db, row.id))
    return templates.TemplateResponse(request, "submission.html", {"active": "queue", "s": view})


@router.get("/api/submissions/{submission_id}")
def submission_json(submission_id: str, request: Request):
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        return submission_view(row, state_of(row), documents_of(db, row.id), events_of(db, row.id))


# ---------------------------------------------------------------------------
# Creating a submission: documents in, a cited application out
# ---------------------------------------------------------------------------
def sample_files(sample_id: str) -> list[tuple[str, bytes]]:
    sample = SAMPLES_BY_ID[sample_id]
    return [(name, (HERE / "samples" / sample_id / name).read_bytes()) for name in sample["files"]]


async def read_uploads(files: list[UploadFile]) -> list[tuple[str, bytes]]:
    if not files or len(files) > config.MAX_UPLOAD_FILES:
        raise DocumentError(f"Upload 1 to {config.MAX_UPLOAD_FILES} files.")
    out = []
    for f in files:
        name = (f.filename or "document").rsplit("/", 1)[-1][:120]
        if not name.lower().endswith(ACCEPTED):
            raise DocumentError(f"{name}: upload a PDF, an .eml email or a .txt file.")
        data = await f.read(config.MAX_UPLOAD_BYTES + 1)
        if len(data) > config.MAX_UPLOAD_BYTES:
            raise DocumentError(f"{name} is over {config.MAX_UPLOAD_BYTES // (1024 * 1024)} MB.")
        out.append((name, data))
    return out


def record_extraction(db: Session, submission_id: str, state: SubmissionState) -> None:
    """The audit trail of what the agent did: one event per value, conflict and dropped fact,
    and one per document it couldn't read."""
    for failed in state.document_errors:
        log_event(db, submission_id, "agent", "couldn't read", detail=failed["message"])
    for field, value in state.answers.items():
        sources = state.sources.get(field, [])
        log_event(db, submission_id, "agent", "extracted", field, new=value,
                  detail="; ".join(s.short() for s in sources))
    for field, candidates in state.conflicts.items():
        log_event(db, submission_id, "agent", "conflict", field,
                  detail=" vs ".join(f"{format_value(field, c.value)} ({c.sources[0].short()})" for c in candidates))
    for dropped in state.dropped:
        log_event(db, submission_id, "agent", "dropped", dropped.field if dropped.field != "claims" else None,
                  new=dropped.value if dropped.field != "claims" else None,
                  detail=f"{dropped.reason}: “{dropped.quote[:120]}” ({dropped.document_name})")


@router.post("/api/submissions")
async def create_submission(request: Request, sample: Optional[str] = Form(None),
                            files: list[UploadFile] = File(default_factory=list)):
    if rate_limited(request):
        return error(429, "You're sending requests too quickly. Please wait a minute and try again.")
    try:
        if sample:
            if sample not in SAMPLES_BY_ID:
                return error(404, "No such sample.")
            raw = sample_files(sample)
        else:
            raw = await read_uploads(files)
        parsed: list[ParsedDocument] = [parse(name, data) for name, data in raw]
    except DocumentError as e:
        return error(422, str(e))

    submission_id = uuid.uuid4().hex[:12]
    request.state.submission_id = submission_id
    tracing.submission_id.set(submission_id)
    docs = [(uuid.uuid4().hex[:12], doc) for doc in parsed]
    started = utc_now()
    try:
        state = extract_packet(docs, session_id=llm_session(submission_id))
    except BudgetExceeded as e:
        log.warning("Budget exceeded creating a submission: %s", e)
        return error(503, "This demo has reached its spending limit for now. Please try again later.")
    except Exception:
        log.exception("Extraction failed for submission %s", submission_id)
        return error(502, "Sorry, reading the documents failed on our side. Please try again.")

    state.timing = {"created": started.isoformat(), "extracted": utc_now().isoformat()}
    business = state.answers.get("business_name", "your business")
    state.owner_chat = owner_chat.start(state, business)
    with Session(get_engine()) as db:
        row = BrokerSubmission(id=submission_id, workspace_id=workspace_id(request), sample=sample,
                               owner_token=secrets.token_urlsafe(16), created_at=started)
        for doc_id, doc in docs:
            db.add(Document(id=doc_id, submission_id=submission_id, filename=doc.filename, kind=doc.kind,
                            text=doc.text, page_starts_json=json.dumps(doc.page_starts)))
            log_event(db, submission_id, "broker", "received", detail=f"{KIND_LABELS[doc.kind]}: {doc.filename}")
        record_extraction(db, submission_id, state)
        save(db, row, state)
        db.commit()
    return {"id": submission_id, "url": f"/submissions/{submission_id}"}


# ---------------------------------------------------------------------------
# Broker actions
# ---------------------------------------------------------------------------
class FieldEdit(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    value: Any = None
    unknown: bool = False      # "nobody knows this": the gap no longer blocks approval
    note: str = Field("", max_length=300)


def editable(row: BrokerSubmission, state: SubmissionState) -> Optional[str]:
    """None if the broker may change the application now, else why not."""
    if row.status in SENT_STATUSES - {"approved"}:
        return "This submission has already gone to carriers."
    return None


def withdraw_approval(db: Session, row: BrokerSubmission, state: SubmissionState, why: str) -> None:
    if state.approved:
        state.approved = False
        row.status = "ready_for_review"
        log_event(db, row.id, "system", "approval withdrawn", detail=why)


@router.post("/api/submissions/{submission_id}/fields/{field}")
def edit_field(submission_id: str, field: str, body: FieldEdit, request: Request):
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        state = state_of(row)
        if (why := editable(row, state)) is not None:
            return error(409, why)
        if field not in set(applicable_fields(state.answers)) | set(ACORD_QUESTIONS):
            return error(422, "That isn't a field on this application.")
        old = state.answers.get(field)
        if body.unknown:
            state.answers.pop(field, None)
            state.sources.pop(field, None)
            state.conflicts.pop(field, None)
            if field not in state.unknown:
                state.unknown.append(field)
            new = "unknown"
        else:
            text = body.value
            try:
                try:
                    new = validate_any(field, text)
                except ValueError:
                    if not isinstance(text, str):
                        raise
                    new = validate_any(field, text.replace(",", "").replace("$", "").strip())
            except (ValueError, TypeError):
                return error(422, f"That doesn't look like a valid {label(field).lower()}.")
            set_answer(state, field, new, Source(kind="broker", note=body.note))
        withdraw_approval(db, row, state, f"{label(field)} was edited")
        log_event(db, row.id, "broker", "marked unknown" if body.unknown else "edited", field,
                  old=old, new=None if body.unknown else new, detail=body.note)
        save(db, row, state)
        db.commit()
        return submission_view(row, state, documents_of(db, row.id), events_of(db, row.id))


class ConflictChoice(BaseModel):
    choice: int = Field(ge=0)


@router.post("/api/submissions/{submission_id}/conflicts/{field}")
def resolve_conflict(submission_id: str, field: str, body: ConflictChoice, request: Request):
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        state = state_of(row)
        if (why := editable(row, state)) is not None:
            return error(409, why)
        candidates = state.conflicts.get(field)
        if not candidates or body.choice >= len(candidates):
            return error(422, "No such choice.")
        chosen = candidates[body.choice]
        others = [format_value(field, c.value) for i, c in enumerate(candidates) if i != body.choice]
        state.conflicts.pop(field)
        for source in chosen.sources:
            set_answer(state, field, chosen.value, source)
        state.sources[field].append(Source(kind="broker", note=f"Chosen over {', '.join(others)}"))
        log_event(db, row.id, "broker", "resolved", field, new=chosen.value,
                  detail=f"Chose {chosen.sources[0].short()} over {', '.join(others)}")
        save(db, row, state)
        db.commit()
        return submission_view(row, state, documents_of(db, row.id), events_of(db, row.id))


@router.post("/api/submissions/{submission_id}/approve")
def approve(submission_id: str, request: Request):
    """The approval gate: nothing reaches a carrier until a broker approves a complete application."""
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        state = state_of(row)
        if row.status in SENT_STATUSES:
            return error(409, "This submission is already approved.")
        blockers = approval_blockers(state)
        if blockers:
            return error(409, "Not ready to approve: " + "; ".join(blockers))
        state.approved = True
        row.status = "approved"
        state.timing["approved"] = utc_now().isoformat()
        log_event(db, row.id, "broker", "approved",
                  detail=f"{len(state.answers)} values, {len(state.unknown)} marked unknown")
        # Appetite: which carriers' published guides fit this application (code, no LLM).
        matches = appetite.match(state.answers)
        state.appetite = {m.carrier: {"decision": m.decision, "reasons": m.reasons} for m in matches}
        state.carriers = appetite.default_selection(matches)
        log_event(db, row.id, "agent", "matched appetite",
                  detail="; ".join(f"{CARRIERS[m.carrier].name}: {m.decision}" for m in matches))
        save(db, row, state)
        db.commit()
        return submission_view(row, state, documents_of(db, row.id), events_of(db, row.id))


# ---------------------------------------------------------------------------
# The owner's gap-fill chat
# ---------------------------------------------------------------------------
def by_token(db: Session, token: str) -> Optional[BrokerSubmission]:
    return db.exec(select(BrokerSubmission).where(BrokerSubmission.owner_token == token)).first()


@router.get("/owner/{token}", response_class=HTMLResponse)
def owner_page(token: str, request: Request):
    with Session(get_engine()) as db:
        row = by_token(db, token)
        state = state_of(row) if row else None
    if row is None or state.owner_chat is None:
        return not_found(request, "This link has expired. Please ask your broker for a new one.")
    return templates.TemplateResponse(request, "owner.html", {
        "token": token, "business": row.name, "messages": state.owner_chat.messages,
        "done": state.owner_done, "max_chars": config.MAX_MESSAGE_CHARS,
        "followups": followups_view(state, owner=True), "followup_url": f"/api/owner/{token}/followups"})


class OwnerMessage(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=config.MAX_MESSAGE_CHARS)


@router.post("/api/owner/{token}/messages")
def owner_message(token: str, body: OwnerMessage, request: Request):
    if rate_limited(request):
        return error(429, "You're sending messages too quickly. Please wait a minute and try again.")
    with Session(get_engine()) as db:
        row = by_token(db, token)
        if row is None or state_of(row).owner_chat is None:
            return error(404, "This link has expired. Please ask your broker for a new one.")
        request.state.submission_id = row.id
        tracing.submission_id.set(row.id)
        state = state_of(row)
        if row.status in SENT_STATUSES:
            return error(409, "Your broker has already sent this application. Please contact them directly.")
        if sum(m["role"] == "user" for m in state.owner_chat.messages) >= config.MAX_MESSAGES_PER_SESSION:
            return error(429, "This conversation has reached its message limit. Please contact your broker.")
        try:
            answer, changes = owner_chat.reply(state, body.message, session_id=llm_session(row.id))
        except BudgetExceeded as e:
            log.warning("Budget exceeded in owner chat %s: %s", row.id, e)
            return error(503, "This demo has reached its spending limit for now. Please try again later.")
        except Exception:
            log.exception("Owner chat failed for %s", row.id)
            return error(502, "Sorry, something went wrong on our side. Please send that again.")
        for field, old, new in changes:
            if new == "unknown":
                log_event(db, row.id, "owner", "doesn't know", field)
            else:
                log_event(db, row.id, "owner", "answered", field, old=old, new=new,
                          detail=f"“{body.message[:200]}”")
        if state.owner_done and "owner_done" not in state.timing:
            state.timing["owner_done"] = utc_now().isoformat()
            log_event(db, row.id, "owner", "finished", detail="Confirmed the summary")
        save(db, row, state)
        db.commit()
    return {"reply": answer, "done": state.owner_done}



# ---------------------------------------------------------------------------
# Carriers: the broker's choice, then the submission agent
# ---------------------------------------------------------------------------
class CarrierChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    carriers: list[str]
    retry_deductible_max: Optional[int] = Field(None, ge=0, le=100_000)


@router.post("/api/submissions/{submission_id}/carriers")
def choose_carriers(submission_id: str, body: CarrierChoice, request: Request):
    """The broker overrides appetite: adds a skipped carrier, drops one, or sets the retry limit."""
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        state = state_of(row)
        if not submit_allowed(state, row.status) or row.status == "submitting":
            return error(409, "Approve the application before choosing carriers.")
        unknown = [c for c in body.carriers if c not in CARRIERS]
        if unknown:
            return error(422, f"No such carrier: {unknown[0]}.")
        current = state.answers.get("deductible") or 0
        if body.retry_deductible_max is not None and body.retry_deductible_max < current:
            return error(422, f"The retry limit can't be below the requested deductible (${current:,}).")
        before, chosen = set(state.carriers), [c for c in CARRIERS if c in body.carriers]
        for slug in chosen:
            if slug not in before:
                note = f"appetite said {state.appetite.get(slug, {}).get('decision', 'nothing')}"
                log_event(db, row.id, "broker", "added carrier", detail=f"{CARRIERS[slug].name} ({note})")
        for slug in before - set(chosen):
            log_event(db, row.id, "broker", "removed carrier", detail=CARRIERS[slug].name)
        if body.retry_deductible_max != state.retry_deductible_max:
            log_event(db, row.id, "broker", "set retry limit", field="deductible",
                      old=state.retry_deductible_max, new=body.retry_deductible_max)
        state.carriers, state.retry_deductible_max = chosen, body.retry_deductible_max
        save(db, row, state)
        db.commit()
        return submission_view(row, state, documents_of(db, row.id), events_of(db, row.id))


# How pages are fetched: headless Chromium. Tests swap in the HTTP driver.
make_driver = submit_browser.default_driver
STALE_AFTER = timedelta(minutes=15)    # a run older than this was cut off (e.g. a restart)


def final_status(results: list[dict]) -> str:
    """quoted: every carrier that could answer did; partial: a carrier still needs a fact or
    hit an error; declined: every carrier said no (or doesn't write the business)."""
    statuses = [r["status"] for r in results]
    if statuses and all(s == "error" for s in statuses):
        return "error"
    if "needs_info" in statuses or "error" in statuses:
        return "partial"
    return "quoted" if "quoted" in statuses else "declined"


def run_summary(results: list[dict], failure: Optional[str]) -> str:
    """The run feed's last line: how the run ended, counted from the results."""
    if failure:
        return failure
    counts = {s: sum(r["status"] == s for r in results) for s in ("quoted", "declined", "needs_info",
                                                                   "not_offered", "error")}
    words = {"quoted": ("quote", "quotes"), "declined": ("decline", "declines"),
             "needs_info": ("carrier needs one more fact", "carriers need one more fact"),
             "not_offered": ("carrier doesn't write this business", "carriers don't write this business"),
             "error": ("portal failed", "portals failed")}
    parts = [f"{n} {words[s][n != 1]}" for s, n in counts.items() if n]
    return "Done: " + (", ".join(parts) if parts else "no results") + "."


def start_run_feed(submission_id: str, carriers: list[str], text: str = "") -> None:
    """The run's first line, written before the request returns, so the run page never sees an
    older run's last line as this run's end."""
    names = [CARRIERS[c].name for c in carriers]
    listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"
    run_feed.emit(submission_id, None, "start", text or f"Submitting the approved application to {listed}.")


def run_submission(submission_id: str, only: Optional[list[str]] = None) -> None:
    """The background job: submit to each chosen carrier (or only some, for a resubmit),
    saving each result as it arrives."""
    with Session(get_engine()) as db:
        row = db.get(BrokerSubmission, submission_id)
        state = state_of(row)
    lock = threading.Lock()

    def saved(result):
        with lock, Session(get_engine()) as db:
            row = db.get(BrokerSubmission, submission_id)
            current = state_of(row)
            current.quotes = [q for q in current.quotes if q["carrier"] != result.carrier] + [result.model_dump()]
            detail = {"quoted": f"${result.premium:,}" if result.premium else "",
                      "declined": result.reason, "needs_info": result.reason,
                      "not_offered": result.reason, "error": result.reason}.get(result.status, "")
            if result.retried:
                detail += f" · {result.retried}"
            log_event(db, row.id, "agent", f"{CARRIERS[result.carrier].name}: {result.status.replace('_', ' ')}",
                      detail=detail[:500])
            followup = followups.open_followup(current, result.model_dump())
            if followup:
                log_event(db, row.id, f"carrier:{result.carrier}", "asked", detail=(
                    f"{followup['question']} Asked of {'the owner' if followup['asked'] == 'owner' else 'you'}."))
            save(db, row, current)
            db.commit()

    try:
        submit_browser.submit_all(only or state.carriers, state.answers, make_driver,
                                  retry_deductible_max=state.retry_deductible_max,
                                  session_id=llm_session(submission_id), on_result=saved,
                                  feed=run_feed.Feed(submission_id))
        failure = None
    except BudgetExceeded:
        failure = "The demo's daily spending limit was reached. Try again tomorrow."
    except Exception:     # e.g. the browser didn't start; the log keeps the exception's type
        log.exception("Submission %s failed", submission_id)
        failure = "The submission agent stopped before finishing. Submit again."
    with Session(get_engine()) as db:
        row = db.get(BrokerSubmission, submission_id)
        state = state_of(row)
        row.status = "error" if failure else final_status(state.quotes)
        state.timing["submitted"] = utc_now().isoformat()
        log_event(db, row.id, "agent", "submission finished", new=row.status, detail=failure or "")
        save(db, row, state)
        db.commit()
        results, status = [q for q in state.quotes if not only or q["carrier"] in only], row.status
    run_feed.emit(submission_id, None, "done", run_summary(results, failure), status=status)


@router.post("/api/submissions/{submission_id}/submit")
def submit_to_carriers(submission_id: str, request: Request):
    """Send the approved application to the chosen carriers. Returns at once; the page polls."""
    if rate_limited(request):
        return error(429, "You're submitting too quickly. Please wait a minute and try again.")
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        state = state_of(row)
        if not submit_allowed(state, row.status):        # the approval gate, enforced here
            return error(409, "A broker has to approve the application first.")
        if row.status == "submitting":
            return error(409, "Already submitting.")
        if not state.carriers:
            return error(422, "Choose at least one carrier.")
        row.status = "submitting"
        state.quotes = [q for q in state.quotes if q["carrier"] not in state.carriers]
        state.timing["submit_started"] = utc_now().isoformat()
        log_event(db, row.id, "broker", "submitted",
                  detail=", ".join(CARRIERS[c].name for c in state.carriers))
        save(db, row, state)
        db.commit()
        row_id, carriers = row.id, list(state.carriers)
    start_run_feed(row_id, carriers)
    job = tracing.run_in_context(lambda: run_submission(row_id))
    if config.SUBMIT_IN_BACKGROUND:
        threading.Thread(target=job, daemon=True, name=f"submit-{row_id}").start()
    else:
        job()
    with Session(get_engine()) as db:
        row = db.get(BrokerSubmission, row_id)
        view = submission_view(row, state_of(row), documents_of(db, row.id), events_of(db, row.id))
    return {**view, "run_url": f"/submissions/{row_id}/run"}


# ---------------------------------------------------------------------------
# Carrier follow-ups: answer a carrier's question, then send that carrier only
# ---------------------------------------------------------------------------
class FollowupAnswer(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    values: dict[str, Any]
    note: str = Field("", max_length=300)


def answer_followup(db: Session, row: BrokerSubmission, slug: str, body: FollowupAnswer, actor: str):
    """Validate, set and audit a follow-up answer. Returns None, or an error response."""
    state = state_of(row)
    if row.status == "submitting":
        return error(409, "The agent is submitting right now. Try again when it's done.")
    try:
        changes = followups.answer(state, slug, body.values, actor, note=body.note)
    except LookupError:
        return error(404, "There's no open question from that carrier.")
    except PermissionError:
        return error(403, "Your broker will answer that one.")
    except ValueError as e:
        return error(422, f"That doesn't look like a valid {label(str(e)).lower()}.")
    name = CARRIERS[slug].name if slug in CARRIERS else slug
    for field, old, new in changes:
        log_event(db, row.id, actor, "answered carrier question", field, old=old, new=new,
                  detail=f"For {name}" + (f": {body.note}" if body.note else ""))
    save(db, row, state)
    db.commit()
    return None


@router.post("/api/submissions/{submission_id}/followups/{slug}")
def broker_followup(submission_id: str, slug: str, body: FollowupAnswer, request: Request):
    """The broker answers a carrier's question. Only the fields it asks for change."""
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        if (failed := answer_followup(db, row, slug, body, "broker")) is not None:
            return failed
        db.refresh(row)
        return submission_view(row, state_of(row), documents_of(db, row.id), events_of(db, row.id))


@router.post("/api/owner/{token}/followups/{slug}")
def owner_followup(token: str, slug: str, body: FollowupAnswer, request: Request):
    """The owner answers a carrier's question about the business, from the owner link."""
    if rate_limited(request):
        return error(429, "You're sending messages too quickly. Please wait a minute and try again.")
    with Session(get_engine()) as db:
        row = by_token(db, token)
        if row is None:
            return error(404, "This link has expired. Please ask your broker for a new one.")
        request.state.submission_id = row.id
        tracing.submission_id.set(row.id)
        if (failed := answer_followup(db, row, slug, body, "owner")) is not None:
            return failed
        db.refresh(row)
        return {"followups": followups_view(state_of(row), owner=True)}


@router.post("/api/submissions/{submission_id}/carriers/{slug}/resubmit")
def resubmit_carrier(submission_id: str, slug: str, request: Request):
    """Send one carrier the approved application again, now with the facts it asked for."""
    if rate_limited(request):
        return error(429, "You're submitting too quickly. Please wait a minute and try again.")
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        state = state_of(row)
        if not submit_allowed(state, row.status):
            return error(409, "A broker has to approve the application first.")
        if row.status == "submitting":
            return error(409, "Already submitting.")
        if slug not in state.carriers:
            return error(404, "That carrier isn't on this submission.")
        last = next((q for q in state.quotes if q["carrier"] == slug), None)
        followup = followups.current(state, slug)
        if not (followups.ready_to_resubmit(state, slug) or (last and last["status"] == "error")):
            if followup and not followup["resolved"]:
                return error(409, f"Answer {CARRIERS[slug].name}'s question first.")
            return error(409, f"{CARRIERS[slug].name} has nothing new to send.")
        answered = ""
        if followups.ready_to_resubmit(state, slug):
            followup["resubmitted_at"] = utc_now().isoformat()
            answered = "; ".join(f"{label(k)}: {format_value(k, v)}" for k, v in followup["answer"].items())
        row.status = "submitting"
        state.quotes = [q for q in state.quotes if q["carrier"] != slug]
        log_event(db, row.id, "broker", "resubmitted",
                  detail=CARRIERS[slug].name + (f", with {answered}" if answered else ""))
        save(db, row, state)
        db.commit()
        row_id = row.id
    start_run_feed(row_id, [slug], f"Sending {CARRIERS[slug].name} the application again"
                                   + (f", with {answered}." if answered else "."))
    job = tracing.run_in_context(lambda: run_submission(row_id, only=[slug]))
    if config.SUBMIT_IN_BACKGROUND:
        threading.Thread(target=job, daemon=True, name=f"resubmit-{row_id}").start()
    else:
        job()
    with Session(get_engine()) as db:
        row = db.get(BrokerSubmission, row_id)
        view = submission_view(row, state_of(row), documents_of(db, row.id), events_of(db, row.id))
    return {**view, "run_url": f"/submissions/{row_id}/run"}


# ---------------------------------------------------------------------------
# Outputs: the application PDF and the quote comparison
# ---------------------------------------------------------------------------
def pdf_sections(state: SubmissionState) -> list[tuple[str, list[str]]]:
    shown = set(applicable_fields(state.answers)) | set(ACORD_QUESTIONS)
    out = []
    for title, fields in SECTIONS:
        if fields is None:
            fields = [q.field for q in applicable_industry_questions(state.answers)]
        out.append((title, [f for f in fields if f in shown]))
    return out


def safe_name(name: str) -> str:
    return "".join(ch if ch.isalnum() else "-" for ch in name).strip("-").lower()[:60] or "submission"


@router.get("/submissions/{submission_id}/application.pdf")
def application_pdf(submission_id: str, request: Request):
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return not_found(request, "No such submission in this workspace.")
        state = state_of(row)
    body = outputs.application_pdf(row.name, pdf_sections(state), state, state.timing.get("approved"))
    return Response(body, media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{safe_name(row.name)}-application.pdf"'})


@router.get("/submissions/{submission_id}/compare", response_class=HTMLResponse)
def compare_page(submission_id: str, request: Request):
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return not_found(request, "No such submission in this workspace.")
        state = state_of(row)
    return templates.TemplateResponse(request, "compare.html", {
        "active": "queue", "s": {"id": row.id, "name": row.name, "status": row.status},
        "c": outputs.comparison(state)})


@router.get("/submissions/{submission_id}/compare.{kind}")
def compare_download(submission_id: str, kind: str, request: Request):
    if kind not in ("csv", "pdf"):
        return not_found(request, "No such download.")
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return not_found(request, "No such submission in this workspace.")
        state = state_of(row)
    name = f"{safe_name(row.name)}-quotes.{kind}"
    if kind == "csv":
        return Response(outputs.comparison_csv(state), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})
    return Response(outputs.comparison_pdf(row.name, state), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{name}"'})
