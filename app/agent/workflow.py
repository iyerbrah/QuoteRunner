"""
A broker's submission: its state, where every value came from, and the rules
for moving it forward.

    intake -> needs_info -> ready_for_review -> approved -> submitting -> quoted | declined | partial

Only a broker approves, and only an approved submission can be sent to a
carrier (submit_allowed). Every change is written to the append-only events
table by log_event(), which is the audit trail on the review page.
"""

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field
from sqlmodel import Session

from app import tracing
from app.agent.intake import IntakeState, format_value, label
from app.agent.questions import BROKER_REQUIRED, PRIORITY, applicable_industry_questions
from app.db import Event, utc_now

Status = Literal["intake", "needs_info", "ready_for_review", "approved", "submitting",
                 "quoted", "declined", "partial", "error"]
SENT_STATUSES = {"approved", "submitting", "quoted", "declined", "partial", "error"}


class Source(BaseModel):
    """Where one value came from."""

    kind: Literal["document", "owner", "broker", "computed"]
    document_id: Optional[str] = None
    document_name: str = ""          # the file name
    document_kind: str = ""          # "Email", "Prior policy", "Loss run"
    page: Optional[int] = None
    start: Optional[int] = None      # character span of the quote in the document's text
    end: Optional[int] = None
    quote: str = ""
    message: Optional[int] = None    # owner chat: which of the owner's messages
    note: str = ""                   # e.g. how a computed value was worked out
    at: datetime = Field(default_factory=utc_now)

    def short(self) -> str:
        if self.kind == "document":
            name = self.document_kind or self.document_name
            return f"{name} p.{self.page}" if self.page else name
        if self.kind == "owner":
            return f"Owner chat, message {self.message}" if self.message else "Owner chat"
        if self.kind == "computed":
            return "Computed from the loss run"
        return "Broker"


class Candidate(BaseModel):
    """One of two or more different values documents gave for the same field."""

    value: Any
    sources: list[Source]


class Claim(BaseModel):
    """One loss-run row, read with its quote and checked in code."""

    date_of_loss: str                # YYYY-MM-DD
    description: str = ""
    incurred_usd: int
    status: Literal["open", "closed"] = "closed"
    source: Source


class Dropped(BaseModel):
    """A fact the model offered that failed the citation check."""

    field: str
    value: Any = None
    quote: str = ""
    document_name: str = ""
    reason: str


class SubmissionState(BaseModel):
    answers: dict[str, Any] = {}
    sources: dict[str, list[Source]] = {}
    conflicts: dict[str, list[Candidate]] = {}
    unknown: list[str] = []              # facts nobody could give (the owner didn't know)
    claims: list[Claim] = []
    loss_run_says_no_losses: bool = False
    dropped: list[Dropped] = []
    owner_chat: Optional[IntakeState] = None
    owner_done: bool = False
    retry_deductible_max: Optional[int] = None   # the highest deductible a carrier retry may use
    carriers: list[str] = []             # chosen at approval
    appetite: dict[str, dict] = {}       # carrier -> {"decision", "reasons"} at approval
    quotes: list[dict] = []
    approved: bool = False
    timing: dict[str, str] = {}          # created, extracted, review_opened, approved, submitted, finished
    advice: dict = {}                    # the broker memo: edits, dismissed flags, sign-off (lane 1)
    followups: list[dict] = []           # carrier questions routed to the owner or broker (lane 2)
    document_errors: list[dict] = []     # documents whose extraction failed: {"document", "message"} (lane 2)


# ---------------------------------------------------------------------------
# Values and their sources
# ---------------------------------------------------------------------------
def set_answer(state: SubmissionState, field: str, value, source: Source) -> None:
    """Record a value. The same value from another source adds a source; a new value replaces them."""
    if field in state.answers and state.answers[field] == value and type(state.answers[field]) is type(value):
        state.sources.setdefault(field, []).append(source)
    else:
        state.answers[field] = value
        state.sources[field] = [source]
    state.conflicts.pop(field, None)
    if field in state.unknown:
        state.unknown.remove(field)


def applicable_fields(answers: dict) -> list[str]:
    """Every field this business's application needs: the owner's and the broker's."""
    return PRIORITY + [q.field for q in applicable_industry_questions(answers)] + BROKER_REQUIRED


def owner_gaps(state: SubmissionState) -> list[str]:
    """Facts only the owner can give that are still missing."""
    owner_fields = PRIORITY + [q.field for q in applicable_industry_questions(state.answers)]
    return [f for f in owner_fields
            if f not in state.answers and f not in state.unknown and f not in state.conflicts]


def broker_gaps(state: SubmissionState) -> list[str]:
    """What the broker must set before approving: the coverage requested and the start date."""
    return [f for f in BROKER_REQUIRED if f not in state.answers and f not in state.conflicts]


def derived_status(state: SubmissionState, current: str) -> str:
    """The status before approval follows from the state; after approval it's set by the submission run."""
    if current in SENT_STATUSES:
        return current
    if state.conflicts or owner_gaps(state) or broker_gaps(state):
        return "needs_info"
    return "ready_for_review"


def approval_blockers(state: SubmissionState) -> list[str]:
    """Why the broker can't approve yet (empty list: they can)."""
    reasons = [f"Pick a value for {label(f).lower()} (the documents disagree)" for f in state.conflicts]
    reasons += [f"Set {label(f).lower()}" for f in broker_gaps(state)]
    reasons += [f"Missing {label(f).lower()}: ask the owner, or mark it unknown" for f in owner_gaps(state)]
    return reasons


def submit_allowed(state: SubmissionState, status: str) -> bool:
    """The approval gate: only a broker-approved submission reaches a carrier."""
    return state.approved and status in ("approved", "partial", "error", "declined", "quoted")


# ---------------------------------------------------------------------------
# Audit trail
# ---------------------------------------------------------------------------
def _text(field: Optional[str], value) -> Optional[str]:
    if value is None:
        return None
    return format_value(field, value) if field else str(value)


def log_event(db: Session, submission_id: str, actor: str, action: str, field: Optional[str] = None,
              old=None, new=None, detail: str = "") -> None:
    """Append one event. The caller commits."""
    db.add(Event(submission_id=submission_id, actor=actor, action=action, field=field,
                 old=_text(field, old), new=_text(field, new), detail=detail[:500],
                 trace_id=tracing.trace_id.get()))
