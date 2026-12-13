"""Fictional carrier portals: the carriers' side of the integration (see app/carriers.py)."""

import json
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlmodel import Session

from app.carriers import CARRIERS, validate_form
from app.db import PortalSubmission, get_engine
from app.web import not_found, templates

router = APIRouter()


@router.get("/portals/{slug}", response_class=HTMLResponse)
def portal_form(request: Request, slug: str):
    carrier = CARRIERS.get(slug)
    if carrier is None:
        return not_found(request, "There is no such carrier portal.")
    return templates.TemplateResponse(request, "portal.html", {"carrier": carrier, "result": None})


@router.post("/portals/{slug}", response_class=HTMLResponse)
async def portal_submit(request: Request, slug: str):
    carrier = CARRIERS.get(slug)
    if carrier is None:
        return not_found(request, "There is no such carrier portal.")
    form = {k: str(v) for k, v in (await request.form()).items()}
    data, errors = validate_form(carrier, form)
    reference = f"{carrier.prefix}-{uuid.uuid4().hex[:6].upper()}"
    if errors:
        result = {"status": "invalid", "errors": errors, "premium": None, "reason": "; ".join(errors)}
    else:
        decision = carrier.decide(data)
        result = {"status": decision.status, "premium": decision.premium, "reason": decision.reason, "errors": []}
    result["reference"] = reference
    with Session(get_engine()) as db:
        db.add(PortalSubmission(carrier=slug, reference=reference, received_json=json.dumps(form),
                                status=result["status"], premium=result["premium"], reason=result["reason"]))
        db.commit()
    return templates.TemplateResponse(request, "portal.html", {"carrier": carrier, "result": result},
                                      status_code=422 if errors else 200)
