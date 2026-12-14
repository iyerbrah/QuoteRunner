"""
The database: Postgres in production (DATABASE_URL), a SQLite file on a
laptop and in tests. It holds every LLM call, request traces, the shared
rate-limit counters, broker submissions and their audit trail, chat
sessions, and what the carrier portals received.
"""

import threading
from datetime import datetime, timezone
from typing import Optional

from sqlmodel import Field, SQLModel, create_engine

from app import config


def utc_now() -> datetime:
    """Current time in UTC, with the time zone attached (SQLModel requires it)."""
    return datetime.now(timezone.utc)


class LLMCall(SQLModel, table=True):
    """One row per call to the LLM, successful or not."""

    __tablename__ = "llm_calls"

    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utc_now, index=True)
    session_id: Optional[str] = Field(default=None, index=True)
    trace_id: Optional[str] = Field(default=None, index=True)  # the web request that made the call
    purpose: str = ""              # e.g. "extract", "word_question", "map_fields"
    role: str                      # "agent" or "customer_sim"
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    success: bool
    error: Optional[str] = None


class EvalRun(SQLModel, table=True):
    """One run of the eval harness: its settings and headline scores."""

    __tablename__ = "eval_runs"

    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utc_now)
    note: Optional[str] = None
    config_json: str
    summary_json: str = "{}"


class EvalConversation(SQLModel, table=True):
    """One simulated customer's conversation within an eval run."""

    __tablename__ = "eval_conversations"

    id: Optional[int] = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="eval_runs.id", index=True)
    persona_id: int
    scores_json: str
    transcript_json: str


class PortalDraft(SQLModel, table=True):
    """A carrier portal's login session and the quote being filled in (the carrier's side)."""

    __tablename__ = "portal_drafts"

    id: str = Field(primary_key=True)          # the session cookie's value
    carrier: str
    created_at: datetime = Field(default_factory=utc_now)
    data_json: str = "{}"                       # clean values from the pages saved so far
    pages_done: int = 0
    expired: bool = False                       # logged out by the portal (a hazard)
    hazards_done_json: str = "[]"               # hazards already shown in this draft's life


class PortalSubmission(SQLModel, table=True):
    """What a carrier portal received, and what it answered (the carrier's side)."""

    __tablename__ = "portal_submissions"

    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utc_now)
    carrier: str
    reference: str = Field(index=True)
    received_json: str
    status: str                    # quoted or declined
    premium: Optional[int] = None
    reason: str = ""
    decision_json: str = "{}"      # the full decision: limits, deductible, exclusions, condition


class PortalMapping(SQLModel, table=True):
    """The agent's cached map from one portal form to the application (the agent's side).
    Keyed by a hash of the form, so a portal that changes its form is mapped again."""

    __tablename__ = "portal_mappings"

    form_hash: str = Field(primary_key=True)
    carrier: str
    created_at: datetime = Field(default_factory=utc_now)
    mapping_json: str


class Trace(SQLModel, table=True):
    """One web request: what it was, how long it took, how it ended. Metadata only:
    no message text, document text or field values, so /ops can be public."""

    __tablename__ = "traces"

    id: str = Field(primary_key=True)
    created_at: datetime = Field(default_factory=utc_now, index=True)
    method: str
    route: str                     # the route pattern, e.g. /api/submissions/{id}/submit
    status_code: int = 0
    latency_ms: int = 0
    workspace_id: Optional[str] = Field(default=None, index=True)
    submission_id: Optional[str] = Field(default=None, index=True)
    error: Optional[str] = None    # exception type only


class PortalStep(SQLModel, table=True):
    """One step the submission agent took on a carrier portal (login, a form page, submit)."""

    __tablename__ = "portal_steps"

    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utc_now, index=True)
    trace_id: Optional[str] = Field(default=None, index=True)
    submission_id: Optional[str] = Field(default=None, index=True)
    carrier: str
    step: str                      # login, page 1, page 2, submit, retry ...
    ms: int = 0
    attempts: int = 1
    ok: bool = True
    error: Optional[str] = None


class RateLimitHit(SQLModel, table=True):
    """Requests per key per minute. In the database, so every server worker shares
    one count and a restart doesn't reset it."""

    __tablename__ = "rate_limits"

    key: str = Field(primary_key=True)         # "ip:1.2.3.4" or "ws:<workspace id>"
    window_start: datetime = Field(primary_key=True)
    count: int = 0


class BrokerSubmission(SQLModel, table=True):
    """One account a broker is working: its documents, application, approval and quotes.
    The working state (answers with their sources, conflicts, owner chat, quotes) is
    app.agent.workflow.SubmissionState, stored as JSON."""

    __tablename__ = "submissions"

    id: str = Field(primary_key=True)
    workspace_id: str = Field(index=True)
    created_at: datetime = Field(default_factory=utc_now, index=True)
    updated_at: datetime = Field(default_factory=utc_now)
    status: str = "intake"         # see app.agent.workflow.Status
    name: str = "New submission"   # the business name once we have it
    sample: Optional[str] = None   # which sample packet it came from, if any
    owner_token: str = Field(index=True, unique=True)
    state_json: str = "{}"


class Document(SQLModel, table=True):
    """A document in a submission: its extracted text (what quotes point into)."""

    __tablename__ = "documents"

    id: str = Field(primary_key=True)
    submission_id: str = Field(index=True)
    created_at: datetime = Field(default_factory=utc_now)
    filename: str
    kind: str                      # email, prior_policy, loss_run, other
    text: str
    page_starts_json: str = "[0]"      # the uploaded file itself is never stored


class Event(SQLModel, table=True):
    """The audit trail: append-only, one row per thing that happened to a submission."""

    __tablename__ = "events"

    id: Optional[int] = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utc_now, index=True)
    submission_id: str = Field(index=True)
    actor: str                     # agent, broker, owner, carrier:<slug>, system
    action: str                    # extracted, dropped, asked, answered, edited, approved, submitted, quoted ...
    field: Optional[str] = None
    old: Optional[str] = None
    new: Optional[str] = None
    detail: str = ""
    trace_id: Optional[str] = None


class RunStep(SQLModel, table=True):
    """One line of the live run feed: what the submission agent is doing on a portal right now.
    In the database, not in memory, because the server runs two workers and the page that
    watches the run may be served by the other one. Display only: the audit trail is events."""

    __tablename__ = "run_steps"

    id: Optional[int] = Field(default=None, primary_key=True)   # the step's seq, in order
    created_at: datetime = Field(default_factory=utc_now)
    submission_id: str = Field(index=True)
    carrier: Optional[str] = None  # a carrier slug, or None for the whole run
    kind: str                      # start, login, page, map, fill, recover, retry, fallback, question, result, done
    text: str
    shot: Optional[str] = None     # a screenshot's file name under data/shots/<submission_id>/
    status: Optional[str] = None   # on a result: quoted, declined, needs_info, not_offered, error


_engine = None
_engine_lock = threading.Lock()


def make_engine(url: Optional[str] = None):
    """Postgres when a URL is given, otherwise the SQLite file at config.DB_PATH."""
    if url:
        # pool_pre_ping: reconnect quietly if Postgres restarted since the last request.
        return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    # The web server and the eval runner use several threads. SQLite's Python
    # driver refuses to share a connection across threads unless told it may.
    return create_engine(f"sqlite:///{config.DB_PATH}", connect_args={"check_same_thread": False})


def get_engine():
    """Open the database on first use and create any missing tables."""
    global _engine
    with _engine_lock:  # two threads starting at once must not both create it
        if _engine is None:
            _engine = make_engine(config.DATABASE_URL)
            SQLModel.metadata.create_all(_engine)
    return _engine
