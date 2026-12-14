"""
The live run feed: one row per thing the submission agent does on a carrier portal,
so the broker can watch the run as it happens (the run page, app/routes/run.py).

    emit(submission_id, carrier, kind, text)   append a step (the run loop calls this)
    steps(submission_id, after)                the steps after a seq, as JSON-ready dicts

The steps live in the database (run_steps), not in memory: the server runs two
workers, and the request watching the run may land on the other one. Screenshots
are JPEG files under data/shots/<submission_id>/. The feed is for display: the
audit trail is still the events table. A failing feed never stops a run.
"""

import logging
import re
from pathlib import Path
from typing import Optional

from sqlmodel import Session, col, select

from app import config
from app.carriers import CARRIERS
from app.db import RunStep, get_engine

log = logging.getLogger("quoterunner")

KINDS = ("start", "login", "page", "map", "fill", "recover", "retry", "fallback", "question", "result", "done")
SHOT_NAME = re.compile(r"^[a-z0-9_-]+-\d+\.jpg$")    # <carrier>-<n>.jpg, nothing that walks a path


def shots_dir(submission_id: str) -> Path:
    """Where a submission's screenshots go: next to the database, in data/shots/<id>/."""
    return config.DB_PATH.parent / "shots" / submission_id


def emit(submission_id: Optional[str], carrier: Optional[str], kind: str, text: str,
         shot: Optional[str] = None, status: Optional[str] = None) -> Optional[int]:
    """Append one step and return its seq. No submission (an eval run): nothing is written."""
    if not submission_id:
        return None
    if kind not in KINDS:
        raise ValueError(f"unknown step kind {kind!r}")
    try:
        with Session(get_engine()) as db:
            row = RunStep(submission_id=submission_id, carrier=carrier, kind=kind, text=text[:300],
                          shot=shot, status=status)
            db.add(row)
            db.commit()
            return row.id
    except Exception:       # the feed is for watching; the run itself must go on
        log.exception("Couldn't record a run step for %s", submission_id)
        return None


def save_shot(submission_id: str, carrier: str, jpeg: bytes) -> Optional[str]:
    """Write one screenshot as <carrier>-<n>.jpg (n counts up per carrier); returns the name."""
    try:
        folder = shots_dir(submission_id)
        folder.mkdir(parents=True, exist_ok=True)
        n = len(list(folder.glob(f"{carrier}-*.jpg"))) + 1
        name = f"{carrier}-{n}.jpg"
        (folder / name).write_bytes(jpeg)
        return name
    except OSError:
        log.exception("Couldn't save a screenshot for %s", submission_id)
        return None


def step_json(row: RunStep) -> dict:
    carrier = CARRIERS.get(row.carrier) if row.carrier else None
    return {"seq": row.id, "carrier": row.carrier, "carrier_name": carrier.name if carrier else "",
            "kind": row.kind, "text": row.text,
            "shot": f"/submissions/{row.submission_id}/run/shots/{row.shot}" if row.shot else None,
            "status": row.status, "at": row.created_at.isoformat()}


def latest_run_start(db: Session, submission_id: str) -> int:
    """The seq just before the latest run began (its run-level start step), or 0."""
    start = db.exec(select(RunStep.id).where(RunStep.submission_id == submission_id, RunStep.kind == "start",
                                             col(RunStep.carrier).is_(None))
                    .order_by(col(RunStep.id).desc())).first()
    return start - 1 if start else 0


def steps(submission_id: str, after: Optional[int] = None) -> list[dict]:
    """Steps with seq > after, in order. after=None: the latest run's steps only."""
    with Session(get_engine()) as db:
        if after is None:
            after = latest_run_start(db, submission_id)
        rows = db.exec(select(RunStep).where(RunStep.submission_id == submission_id, RunStep.id > after)
                       .order_by(RunStep.id)).all()
        return [step_json(r) for r in rows]


def last_seq(submission_id: str) -> int:
    with Session(get_engine()) as db:
        return db.exec(select(RunStep.id).where(RunStep.submission_id == submission_id)
                       .order_by(col(RunStep.id).desc())).first() or 0


class Feed:
    """The run loop's handle on the feed for one submission: steps and screenshots.
    submit_browser calls it as feed(carrier, kind, text, status=..., shot_bytes=...)."""

    def __init__(self, submission_id: str):
        self.submission_id = submission_id

    def __call__(self, carrier: Optional[str], kind: str, text: str, status: Optional[str] = None,
                 shot_bytes: Optional[bytes] = None) -> None:
        shot = save_shot(self.submission_id, carrier or "run", shot_bytes) if shot_bytes else None
        emit(self.submission_id, carrier, kind, text, shot=shot, status=status)
