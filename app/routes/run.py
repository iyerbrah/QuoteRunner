"""
Lane 2 (agency): the live run feed and carrier follow-ups.

  GET  /api/submissions/{id}/run?after=<seq>      {"status", "steps": [...]}: the feed, as JSON (polling)
  GET  /submissions/{id}/run/events?after=<seq>   the same steps as Server-Sent Events, until the run is done
  GET  /submissions/{id}/run/shots/{name}         a screenshot the agent took on a portal page

Without ?after the feed starts at the latest run's first step; ?after=0 gives every step.
The page that shows the feed (/submissions/{id}/run) belongs to app/routes/ui.py.
Everything is workspace-checked the same way as the review page (broker.load).
"""

import json
import time
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, StreamingResponse
from sqlmodel import Session, col, select

from app.agent import run_feed
from app.db import BrokerSubmission, RunStep, get_engine
from app.routes.broker import load
from app.web import error

router = APIRouter()

POLL_SECONDS = 0.5          # how often the stream looks for new steps
STREAM_TIMEOUT = 15 * 60    # a stream never outlives this many seconds
KEEPALIVE = 15            # seconds between comment lines while nothing happens
QUIET_END = 10              # seconds with no new steps, no run going and no "done": the run was cut off


def _status(submission_id: str) -> str:
    with Session(get_engine()) as db:
        row = db.get(BrokerSubmission, submission_id)
        return row.status if row else "error"


def _last_kind(submission_id: str) -> Optional[str]:
    with Session(get_engine()) as db:
        return db.exec(select(RunStep.kind).where(RunStep.submission_id == submission_id)
                       .order_by(col(RunStep.id).desc())).first()


def _sse(step: dict) -> str:
    return f"data: {json.dumps(step)}\n\n"


@router.get("/api/submissions/{submission_id}/run")
def run_json(submission_id: str, request: Request, after: Optional[int] = None):
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        status = row.status
    return {"status": status, "steps": run_feed.steps(submission_id, after)}


def stream(submission_id: str, after: Optional[int]):
    """Yield each new step as an SSE message. Ends after the run's "done" step (once nothing
    is running), when a cut-off run has gone quiet, or at the timeout."""
    started = quiet_since = last_sent = time.monotonic()
    while time.monotonic() - started < STREAM_TIMEOUT:
        new = run_feed.steps(submission_id, after)
        for step in new:
            after = step["seq"]
            yield _sse(step)
        if new:
            quiet_since = last_sent = time.monotonic()
        elif time.monotonic() - last_sent > KEEPALIVE:
            last_sent = time.monotonic()
            yield ": still working\n\n"     # a comment line: keeps proxies from closing a quiet stream
        if _status(submission_id) != "submitting":
            last = _last_kind(submission_id)
            if last in (None, "done"):
                return
            if time.monotonic() - quiet_since > QUIET_END:
                yield _sse({"seq": after, "carrier": None, "carrier_name": "", "kind": "done",
                            "text": "The run stopped before finishing. Submit again.", "shot": None,
                            "status": "error", "at": None})
                return
        time.sleep(POLL_SECONDS)
    yield ": timeout\n\n"


@router.get("/submissions/{submission_id}/run/events")
def run_events(submission_id: str, request: Request, after: Optional[int] = None):
    with Session(get_engine()) as db:
        if load(db, request, submission_id) is None:
            return error(404, "No such submission in this workspace.")
    if after is None:     # pin the starting point now, so a run starting later isn't skipped
        with Session(get_engine()) as db:
            after = run_feed.latest_run_start(db, submission_id)
    return StreamingResponse(stream(submission_id, after), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/submissions/{submission_id}/run/shots/{name}")
def run_shot(submission_id: str, name: str, request: Request):
    with Session(get_engine()) as db:
        if load(db, request, submission_id) is None:
            return error(404, "No such submission in this workspace.")
    path = run_feed.shots_dir(submission_id) / name
    if not run_feed.SHOT_NAME.match(name) or not path.is_file():
        return error(404, "No such screenshot.")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})
