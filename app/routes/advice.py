"""
The broker memo API.

  GET  /api/submissions/{id}/memo   the memo (advice.build_memo) as JSON
  POST /api/submissions/{id}/memo   {"note", "dismissed", "approve"}: the broker's edits and sign-off

The advice itself is recomputed from the submission each time (plain rules); only the
broker's edits are stored, in state.advice. Every change is audited. Sign-off needs at
least one quote, and any later edit withdraws it, so a signed memo is the memo as signed.
"""

from typing import Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

from app.agent.advice import build_memo
from app.agent.workflow import log_event
from app.db import get_engine, utc_now
from app.routes.broker import load, save, state_of
from app.web import error, rate_limited

router = APIRouter()


class MemoEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: Optional[str] = Field(None, max_length=2000)     # None: leave the note as it is
    dismissed: Optional[list[str]] = Field(None, max_length=100)
    approve: bool = False


@router.get("/api/submissions/{submission_id}/memo")
def memo_json(submission_id: str, request: Request):
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        return build_memo(state_of(row)).model_dump(mode="json")


@router.post("/api/submissions/{submission_id}/memo")
def edit_memo(submission_id: str, body: MemoEdit, request: Request):
    if rate_limited(request):
        return error(429, "You're sending requests too quickly. Please wait a minute and try again.")
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return error(404, "No such submission in this workspace.")
        state = state_of(row)
        before = build_memo(state)
        edits = dict(state.advice or {})

        changes = []
        if body.note is not None and body.note.strip() != before.note:
            edits["note"] = body.note.strip()
            changes.append("note")
        if body.dismissed is not None:
            known = {f.id for f in before.flags}
            dismissed = [i for i in dict.fromkeys(body.dismissed) if i in known]   # unknown ids are ignored
            if set(dismissed) != set(before.dismissed):
                added = sorted(set(dismissed) - set(before.dismissed))
                restored = sorted(set(before.dismissed) - set(dismissed))
                edits["dismissed"] = dismissed
                changes.append("; ".join(filter(None, [f"dismissed {', '.join(added)}" if added else "",
                                                       f"restored {', '.join(restored)}" if restored else ""])))

        if body.approve:
            if not any(q.get("status") == "quoted" for q in state.quotes):
                return error(409, "Nothing to sign off yet: no carrier has quoted.")
        if changes:
            log_event(db, row.id, "broker", "edited memo", detail="; ".join(changes))
            if edits.get("approved"):
                edits["approved"], edits["approved_at"] = False, None
                log_event(db, row.id, "broker", "memo sign-off withdrawn", detail="The memo was edited.")
        if body.approve and not edits.get("approved"):
            edits["approved"], edits["approved_at"] = True, utc_now().isoformat()
            memo = build_memo(state.model_copy(update={"advice": edits}))
            rec = memo.recommendation.carrier_name if memo.recommendation else ""
            log_event(db, row.id, "broker", "signed off memo",
                      detail=f"{len(memo.active())} open flags" + (f"; recommends {rec}" if rec else ""))

        state.advice = edits
        save(db, row, state)
        db.commit()
        return build_memo(state).model_dump(mode="json")
