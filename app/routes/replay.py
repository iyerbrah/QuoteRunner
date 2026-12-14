"""Watch it work: a recorded run, replayed in the browser. No model call, no portal.

  GET  /replay      the replay page; app/static/replay.js plays the recording

A recording (app/static/replay/<id>.json) is a list of beats on one clock:
  {"t": seconds from the start, "caption": {...}}   a stage explained to the visitor
  {"t": ..., "step": Step}                          one line of the live run feed, the same
                                                    JSON the run page gets (app/agent/run_feed.py)
The page draws steps with the run page's own theatre (app/static/run.js), so the replay
looks exactly like a live run. "recorded": true means the steps are a real run's feed
(provenance says which run); false means the file was assembled by hand from the real
code paths, and the page warns about it.
"""

import json
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from app.version import COMMIT
from app.web import templates

router = APIRouter()

RECORDINGS = Path(__file__).resolve().parent.parent / "static" / "replay"
DEFAULT = "golden-kitchen"

Kind = Literal["start", "login", "page", "map", "fill", "recover", "retry", "fallback", "question", "result",
               "done"]


class Step(BaseModel):
    """One run-feed step (interface B), as app/routes/run.py serves it, minus "at"."""

    seq: int
    carrier: Optional[str]
    carrier_name: str = ""
    kind: Kind
    text: str
    shot: Optional[str] = None
    status: Optional[str] = None


class Caption(BaseModel):
    stage: int
    title: str
    text: str
    facts: list[list[str]] = []          # [label, value, where it came from]
    chat: list[list[str]] = []           # [who, words]
    flags: list[list[str]] = []          # [severity, title, detail]
    recommendation: list[str] = []       # [carrier name, reason, reason, ...]


class Beat(BaseModel):
    t: float
    caption: Optional[Caption] = None
    step: Optional[Step] = None


class Recording(BaseModel):
    id: str
    title: str
    recorded: bool
    provenance: str                      # e.g. "recorded from a local run on 2026-12-14, gpt-6-luna"
    provenance_note: str
    stages: int
    beats: list[Beat]


def load(recording_id: str = DEFAULT) -> Recording:
    """Read and validate a recording; a broken file fails here, not in a visitor's browser."""
    return Recording.model_validate(json.loads((RECORDINGS / f"{recording_id}.json").read_text()))


@router.get("/replay", response_class=HTMLResponse)
def replay(request: Request):
    rec = load()
    return templates.TemplateResponse(request, "replay.html", {
        "active": "how", "rec": rec, "src": f"/static/replay/{rec.id}.json?v={COMMIT}"})
