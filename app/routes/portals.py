"""
The fictional carrier portals: the carriers' side of the integration (see app/carriers/).

Like real agent portals, each one has:
  GET  /portals/{slug}                    the sign-in page
  POST /portals/{slug}/login              demo login (password in config.PORTAL_PASSWORD)
  GET  /portals/{slug}/quote/new          start a new quote
  GET  /portals/{slug}/quote/{n}          page n of the application
  POST /portals/{slug}/quote/{n}          save page n: checked field by field, errors shown inline
  GET  /portals/{slug}/quote/confirm      review, with a required confirmation box
  POST /portals/{slug}/quote/confirm      submit: the carrier's private rules decide
  GET  /portals/{slug}/logout

and its own problems (config.PORTAL_HAZARDS): Granite logs you out once after the
first page; Harborline's rating page fails with a 503 the first time it's saved;
Lakeside's operations page is slow. Each hazard happens once per quote.
"""

import json
import secrets
import time
import uuid
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlmodel import Session

from app import config
from app.carriers import CARRIERS, Carrier, validate_page, visible
from app.db import PortalDraft, PortalSubmission, get_engine, utc_now
from app.web import not_found, templates

router = APIRouter()


def cookie_name(slug: str) -> str:
    return f"portal_{slug}"


def load_draft(request: Request, slug: str) -> Optional[PortalDraft]:
    draft_id = request.cookies.get(cookie_name(slug))
    if not draft_id:
        return None
    with Session(get_engine()) as db:
        draft = db.get(PortalDraft, draft_id)
    return draft if draft and draft.carrier == slug else None


def save_draft(draft: PortalDraft) -> None:
    with Session(get_engine()) as db:
        db.merge(draft)
        db.commit()


def hazard(carrier: Carrier, draft: PortalDraft, name: str, page: int) -> bool:
    """True the first time this hazard applies to this page in this draft's life."""
    if not config.PORTAL_HAZARDS or carrier.hazards.get(name) != page:
        return False
    done = json.loads(draft.hazards_done_json)
    if name in done:
        return False
    draft.hazards_done_json = json.dumps(done + [name])
    return True


def to_login(slug: str, message: str, next_url: str) -> RedirectResponse:
    response = RedirectResponse(f"/portals/{slug}?next={next_url}&m={message}", status_code=303)
    return response


def shown_values(carrier: Carrier, data: dict) -> list:
    """The confirm page's list: every field that was shown, in order."""
    return [f for f in carrier.fields if f.name in data and visible(f, {k: str(v) for k, v in data.items()})]


# ---------------------------------------------------------------------------
# Sign in
# ---------------------------------------------------------------------------
LOGIN_MESSAGES = {"expired": "Your session has expired. Please sign in again; your saved pages are kept.",
                  "required": "Please sign in to continue.", "wrong": "That password isn't right."}


@router.get("/portals/{slug}", response_class=HTMLResponse)
def login_page(request: Request, slug: str, next: str = "", m: str = ""):
    carrier = CARRIERS.get(slug)
    if carrier is None:
        return not_found(request, "There is no such carrier portal.")
    return templates.TemplateResponse(request, "portal_login.html", {
        "carrier": carrier, "next": next if next.startswith(f"/portals/{slug}/") else "",
        "message": LOGIN_MESSAGES.get(m, "")})


@router.post("/portals/{slug}/login")
async def login(request: Request, slug: str):
    carrier = CARRIERS.get(slug)
    if carrier is None:
        return not_found(request, "There is no such carrier portal.")
    form = await request.form()
    next_url = str(form.get("next") or "")
    if form.get("password") != config.PORTAL_PASSWORD:
        return to_login(slug, "wrong", next_url)
    # Signing in again after the portal logged you out keeps the pages already saved.
    old = load_draft(request, slug)
    if old and old.expired:
        draft = PortalDraft(id=secrets.token_urlsafe(16), carrier=slug, data_json=old.data_json,
                            pages_done=old.pages_done, hazards_done_json=old.hazards_done_json)
    else:
        draft = PortalDraft(id=secrets.token_urlsafe(16), carrier=slug)
        next_url = ""
    save_draft(draft)
    target = next_url if next_url.startswith(f"/portals/{slug}/quote/") else f"/portals/{slug}/quote/1"
    response = RedirectResponse(target, status_code=303)
    response.set_cookie(cookie_name(slug), draft.id, httponly=True, samesite="lax", path=f"/portals/{slug}")
    return response


@router.get("/portals/{slug}/logout")
def logout(slug: str):
    response = RedirectResponse(f"/portals/{slug}", status_code=303)
    response.delete_cookie(cookie_name(slug), path=f"/portals/{slug}")
    return response


# ---------------------------------------------------------------------------
# The application pages
# ---------------------------------------------------------------------------
def active_draft(request: Request, carrier: Carrier, here: str):
    """The signed-in draft, or a redirect to sign in."""
    draft = load_draft(request, carrier.slug)
    if draft is None:
        return None, to_login(carrier.slug, "required", here)
    if draft.expired:
        return None, to_login(carrier.slug, "expired", here)
    return draft, None


@router.get("/portals/{slug}/quote/new")
def new_quote(request: Request, slug: str):
    carrier = CARRIERS.get(slug)
    if carrier is None:
        return not_found(request, "There is no such carrier portal.")
    draft, redirect = active_draft(request, carrier, f"/portals/{slug}/quote/1")
    if redirect:
        return redirect
    draft.data_json, draft.pages_done, draft.hazards_done_json = "{}", 0, "[]"
    save_draft(draft)
    return RedirectResponse(f"/portals/{slug}/quote/1", status_code=303)


def render_page(request: Request, carrier: Carrier, number: int, values: dict, errors: dict, status: int = 200):
    page = next(p for p in carrier.pages if p.number == number)
    on_page = {f.name for f in carrier.page_fields(number)}
    shown = {k: str(v) for k, v in values.items()}
    # A field that depends on an answer from an EARLIER page is shown or left out by the server;
    # one that depends on this page's answers is toggled by the page's script as you fill it in.
    fields = [f for f in carrier.page_fields(number)
              if f.show_if is None or f.show_if[0] in on_page or visible(f, shown)]
    return templates.TemplateResponse(request, "portal_page.html", {
        "carrier": carrier, "page": page, "fields": fields, "on_page": on_page,
        "values": shown, "errors": errors}, status_code=status)


@router.get("/portals/{slug}/quote/confirm", response_class=HTMLResponse)
def confirm_page(request: Request, slug: str):
    carrier = CARRIERS.get(slug)
    if carrier is None:
        return not_found(request, "There is no such carrier portal.")
    draft, redirect = active_draft(request, carrier, f"/portals/{slug}/quote/confirm")
    if redirect:
        return redirect
    if draft.pages_done < len(carrier.pages):
        return RedirectResponse(f"/portals/{slug}/quote/{draft.pages_done + 1}", status_code=303)
    data = json.loads(draft.data_json)
    return templates.TemplateResponse(request, "portal_confirm.html", {
        "carrier": carrier, "fields": shown_values(carrier, data), "values": data, "error": ""})


@router.get("/portals/{slug}/quote/{number}", response_class=HTMLResponse)
def page_form(request: Request, slug: str, number: int):
    carrier = CARRIERS.get(slug)
    if carrier is None or not 1 <= number <= len(carrier.pages):
        return not_found(request, "There is no such page.")
    draft, redirect = active_draft(request, carrier, f"/portals/{slug}/quote/{number}")
    if redirect:
        return redirect
    if number > draft.pages_done + 1:   # pages are filled in order
        return RedirectResponse(f"/portals/{slug}/quote/{draft.pages_done + 1}", status_code=303)
    if hazard(carrier, draft, "slow_page", number):
        save_draft(draft)
        time.sleep(carrier.hazards.get("slow_seconds", 2.0))
    return render_page(request, carrier, number, json.loads(draft.data_json), {})


@router.post("/portals/{slug}/quote/confirm", response_class=HTMLResponse)
async def submit_quote(request: Request, slug: str):
    carrier = CARRIERS.get(slug)
    if carrier is None:
        return not_found(request, "There is no such carrier portal.")
    draft, redirect = active_draft(request, carrier, f"/portals/{slug}/quote/confirm")
    if redirect:
        return redirect
    data = json.loads(draft.data_json)
    if draft.pages_done < len(carrier.pages):
        return RedirectResponse(f"/portals/{slug}/quote/{draft.pages_done + 1}", status_code=303)
    form = await request.form()
    if form.get("attest") != "yes":
        return templates.TemplateResponse(request, "portal_confirm.html", {
            "carrier": carrier, "fields": shown_values(carrier, data), "values": data,
            "error": "Please confirm the information is accurate."}, status_code=422)

    decision = carrier.decide(data)
    reference = f"{carrier.prefix}-{uuid.uuid4().hex[:6].upper()}"
    expires_on = (utc_now() + timedelta(days=config.QUOTE_VALID_DAYS)).date()
    result = {**decision.model_dump(), "reference": reference, "expires_on": expires_on.strftime("%m/%d/%Y")}
    with Session(get_engine()) as db:
        db.add(PortalSubmission(carrier=slug, reference=reference, received_json=json.dumps(data),
                                status=decision.status, premium=decision.premium, reason=decision.reason,
                                decision_json=json.dumps(result)))
        db.commit()
    draft.data_json, draft.pages_done, draft.hazards_done_json = "{}", 0, "[]"   # ready for the next quote
    save_draft(draft)
    return templates.TemplateResponse(request, "portal_result.html", {"carrier": carrier, "result": result})


@router.post("/portals/{slug}/quote/{number}", response_class=HTMLResponse)
async def save_page(request: Request, slug: str, number: int):
    carrier = CARRIERS.get(slug)
    if carrier is None or not 1 <= number <= len(carrier.pages):
        return not_found(request, "There is no such page.")
    draft, redirect = active_draft(request, carrier, f"/portals/{slug}/quote/{number}")
    if redirect:
        return redirect
    if number > draft.pages_done + 1:
        return RedirectResponse(f"/portals/{slug}/quote/{draft.pages_done + 1}", status_code=303)
    if hazard(carrier, draft, "flaky_page", number):
        save_draft(draft)
        return templates.TemplateResponse(request, "portal_unavailable.html", {"carrier": carrier},
                                          status_code=503)
    form = {k: str(v) for k, v in (await request.form()).items()}
    data = json.loads(draft.data_json)
    earlier = {k: v for k, v in data.items() if carrier_page_of(carrier, k) < number}
    clean, errors = validate_page(carrier, number, form, earlier)
    if errors:
        return render_page(request, carrier, number, {**data, **form}, {e["field"]: e["message"] for e in errors},
                           status=422)
    # Replace this page's values (a field hidden now must not keep an old value).
    data = {**earlier, **clean}
    draft.data_json, draft.pages_done = json.dumps(data), number
    if hazard(carrier, draft, "session_expires_after_page", number):
        draft.expired = True
    save_draft(draft)
    next_url = f"/portals/{slug}/quote/{number + 1}" if number < len(carrier.pages) else f"/portals/{slug}/quote/confirm"
    return RedirectResponse(next_url, status_code=303)


def carrier_page_of(carrier: Carrier, field: str) -> int:
    return next((f.page for f in carrier.fields if f.name == field), 0)
