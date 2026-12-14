"""
Lane 3 (interface): pages built on top of the broker desk.

  GET /submissions/{id}/run           the run theatre: one lane per chosen carrier, live
  GET /submissions/{id}/proposal.pdf  the client proposal, only after the broker signs off the memo

Both are workspace-checked with the broker desk's own load(), so another workspace gets a 404.
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from sqlmodel import Session

from app.agent import proposal
from app.carriers import CARRIERS
from app.db import get_engine
from app.routes.broker import load, safe_name, state_of
from app.web import not_found, templates

router = APIRouter()


@router.get("/submissions/{submission_id}/run", response_class=HTMLResponse)
def run_page(submission_id: str, request: Request):
    """The run theatre. The page itself is static; run.js follows the live feed
    (/submissions/{id}/run/events) and draws each step into its carrier's lane."""
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return not_found(request, "No such submission in this workspace.")
        state = state_of(row)
    if not state.approved or not state.carriers:
        # Nothing has been sent (or nothing could be): the review page says what's next.
        return RedirectResponse(f"/submissions/{row.id}", status_code=303)
    lanes = [{"slug": slug, "name": CARRIERS[slug].name} for slug in state.carriers if slug in CARRIERS]
    return templates.TemplateResponse(request, "run.html", {
        "active": "queue", "s": {"id": row.id, "name": row.name, "status": row.status},
        "lanes": lanes, "live": row.status == "submitting"})


@router.get("/submissions/{submission_id}/proposal.pdf")
def proposal_pdf(submission_id: str, request: Request):
    """What the broker sends the client: built in code from the quotes and the signed-off memo."""
    with Session(get_engine()) as db:
        row = load(db, request, submission_id)
        if row is None:
            return not_found(request, "No such submission in this workspace.")
        state = state_of(row)
    memo = proposal.memo_of(state)
    if memo is None or not memo.get("approved"):
        return PlainTextResponse("Sign off the broker memo first. The client proposal is built from it.",
                                 status_code=409)
    if not any(q.get("status") == "quoted" for q in state.quotes):
        return PlainTextResponse("No carrier has quoted yet, so there is nothing to propose.", status_code=409)
    body = proposal.proposal_pdf(row.name, state, memo)
    return Response(body, media_type="application/pdf", headers={
        "Content-Disposition": f'inline; filename="{safe_name(row.name)}-proposal.pdf"'})
