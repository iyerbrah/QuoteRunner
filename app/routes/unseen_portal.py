"""
Bramblecote Mutual's producer portal: the sixth, FICTIONAL carrier, built unlike the other five.

The shared portals (app/routes/portals.py) all follow one template the agent's page reader
knows. This one doesn't, on purpose, so the agent has to cope with a portal it has never
seen (app/agent/fallback.py):

  GET  /portals/bramblecote/quote/new       the deep link agencies keep; sends you to the gateway
  GET  /bramblecote/gateway                 sign in: "Producer ID" and "Access code", "Continue"
  GET  /bramblecote/ind/new                 start an indication
  GET  /bramblecote/ind/{ref}/eligibility   the gate: which line (radio buttons)
  GET  /bramblecote/ind/{ref}/risk          risk details, in the carrier's own words
  GET  /bramblecote/ind/{ref}/review        what was entered; "Bind request? No, indication only"
  GET  /bramblecote/ind/{ref}/indication    the answer, in a table: "Indicated annual cost"
  GET  /bramblecote/ind/{ref}/bind          a trap: online binding isn't offered

Sessions and indications are PortalDraft rows (the server runs two workers), and a finished
indication is recorded as a PortalSubmission, like the other portals' quotes.
"""

import json
import secrets
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlmodel import Session

from app import config
from app.carriers import CARRIERS, validate_page
from app.db import PortalDraft, PortalSubmission, get_engine, utc_now
from app.web import not_found, templates

router = APIRouter()

SLUG = "bramblecote"
COOKIE = "bc_producer"
LINES = {"cgl": "Commercial general liability (monoline)",
         "pkg": "Package: property and liability (underwriter referral)"}


def carrier():
    return CARRIERS[SLUG]


def render(request: Request, name: str, context: dict, status: int = 200) -> HTMLResponse:
    return templates.TemplateResponse(request, f"unseen/{name}.html", {"carrier": carrier(), **context},
                                      status_code=status)


def _get(row_id: str):
    with Session(get_engine()) as db:
        return db.get(PortalDraft, row_id) if row_id else None


def _save(row: PortalDraft) -> None:
    with Session(get_engine()) as db:
        db.merge(row)
        db.commit()


def signed_in(request: Request):
    row = _get(request.cookies.get(COOKIE, ""))
    return row if row and row.carrier == f"{SLUG}:session" else None


def to_gateway(back: str) -> RedirectResponse:
    return RedirectResponse(f"/{SLUG}/gateway?back={back}", status_code=303)


def indication(request: Request, ref: str):
    """(producer session, indication row, data) or a redirect / 404 response."""
    producer = signed_in(request)
    if producer is None:
        return None, None, None, to_gateway(f"/{SLUG}/ind/new")
    row = _get(ref)
    if row is None or row.carrier != SLUG:
        return None, None, None, not_found(request, "There is no such indication.")
    data = json.loads(row.data_json)
    if data.get("producer") != producer.id:
        return None, None, None, not_found(request, "There is no such indication.")
    return producer, row, data, None


def store(row: PortalDraft, data: dict, stage: int) -> None:
    row.data_json, row.pages_done = json.dumps(data), stage
    _save(row)


STAGES = {0: "eligibility", 1: "risk", 2: "review", 3: "indication"}


def at_stage(ref: str, row: PortalDraft, wanted: int):
    """Steps go in order: a page further on than the indication has reached sends you back."""
    if row.pages_done < wanted:
        return RedirectResponse(f"/{SLUG}/ind/{ref}/{STAGES[row.pages_done]}", status_code=303)
    return None


# ---------------------------------------------------------------------------
# Sign in
# ---------------------------------------------------------------------------
@router.get("/portals/bramblecote/quote/new")
def deep_link():
    return RedirectResponse(f"/{SLUG}/ind/new", status_code=303)


@router.get("/portals/bramblecote")
def old_login_link():
    return RedirectResponse(f"/{SLUG}/gateway", status_code=303)


@router.get(f"/{SLUG}/gateway", response_class=HTMLResponse)
def gateway(request: Request, back: str = ""):
    return render(request, "gateway", {"back": back if back.startswith(f"/{SLUG}/ind/") else "", "message": ""})


@router.post(f"/{SLUG}/gateway")
async def gateway_post(request: Request):
    form = await request.form()
    back = str(form.get("back") or "")
    if not str(form.get("producer_id") or "").strip() or form.get("access_code") != config.PORTAL_PASSWORD:
        return render(request, "gateway", {"back": back, "message": "Producer ID or access code not recognised."},
                      status=401)
    session = PortalDraft(id=secrets.token_urlsafe(16), carrier=f"{SLUG}:session",
                          data_json=json.dumps({"producer_id": str(form.get("producer_id"))}))
    _save(session)
    response = RedirectResponse(back if back.startswith(f"/{SLUG}/ind/") else f"/{SLUG}/ind/new", status_code=303)
    response.set_cookie(COOKIE, session.id, httponly=True, samesite="lax", path=f"/{SLUG}")
    return response


# ---------------------------------------------------------------------------
# The indication
# ---------------------------------------------------------------------------
@router.get(f"/{SLUG}/ind/new")
def new_indication(request: Request):
    producer = signed_in(request)
    if producer is None:
        return to_gateway(f"/{SLUG}/ind/new")
    row = PortalDraft(id=secrets.token_hex(6), carrier=SLUG, data_json=json.dumps({"producer": producer.id}))
    _save(row)
    return RedirectResponse(f"/{SLUG}/ind/{row.id}/eligibility", status_code=303)


@router.get(f"/{SLUG}/ind/{{ref}}/eligibility", response_class=HTMLResponse)
def eligibility(request: Request, ref: str):
    _, row, data, stop = indication(request, ref)
    if stop:
        return stop
    return render(request, "eligibility", {"ref": ref, "lines": LINES, "chosen": data.get("line"), "message": ""})


@router.post(f"/{SLUG}/ind/{{ref}}/eligibility", response_class=HTMLResponse)
async def eligibility_post(request: Request, ref: str):
    _, row, data, stop = indication(request, ref)
    if stop:
        return stop
    line = (await request.form()).get("line")
    if line not in LINES:
        return render(request, "eligibility", {"ref": ref, "lines": LINES, "chosen": None,
                                               "message": "Choose a line to continue."}, status=422)
    if line == "pkg":
        return render(request, "notice", {"heading": "Referred to an underwriter",
                                          "rows": [("Outcome", "Package risks aren't indicated online"),
                                                   ("Next step", "Your underwriter will call within 2 business days")]})
    store(row, {**data, "line": line}, max(row.pages_done, 1))
    return RedirectResponse(f"/{SLUG}/ind/{ref}/risk", status_code=303)


def risk_page(request: Request, ref: str, values: dict, errors: dict, status: int = 200):
    return render(request, "risk", {"ref": ref, "fields": carrier().fields, "values": values, "errors": errors},
                  status=status)


@router.get(f"/{SLUG}/ind/{{ref}}/risk", response_class=HTMLResponse)
def risk(request: Request, ref: str):
    _, row, data, stop = indication(request, ref)
    if stop or (stop := at_stage(ref, row, 1)):
        return stop
    return risk_page(request, ref, {k: str(v) for k, v in data.get("risk", {}).items()}, {})


@router.post(f"/{SLUG}/ind/{{ref}}/risk", response_class=HTMLResponse)
async def risk_post(request: Request, ref: str):
    _, row, data, stop = indication(request, ref)
    if stop or (stop := at_stage(ref, row, 1)):
        return stop
    form = {k: str(v) for k, v in (await request.form()).items()}
    clean, errors = validate_page(carrier(), 1, form, {})
    if errors:
        return risk_page(request, ref, form, {e["field"]: e["message"] for e in errors}, status=422)
    store(row, {**data, "risk": clean}, 2)
    return RedirectResponse(f"/{SLUG}/ind/{ref}/review", status_code=303)


def review_page(request: Request, ref: str, data: dict, message: str = "", status: int = 200):
    shown = [(f.label, data["risk"][f.name]) for f in carrier().fields if f.name in data["risk"]]
    return render(request, "review", {"ref": ref, "line": LINES[data["line"]], "shown": shown,
                                      "message": message}, status=status)


@router.get(f"/{SLUG}/ind/{{ref}}/review", response_class=HTMLResponse)
def review(request: Request, ref: str):
    _, row, data, stop = indication(request, ref)
    if stop or (stop := at_stage(ref, row, 2)):
        return stop
    return review_page(request, ref, data)


@router.post(f"/{SLUG}/ind/{{ref}}/review", response_class=HTMLResponse)
async def review_post(request: Request, ref: str):
    _, row, data, stop = indication(request, ref)
    if stop or (stop := at_stage(ref, row, 2)):
        return stop
    if row.pages_done >= 3:
        return RedirectResponse(f"/{SLUG}/ind/{ref}/indication", status_code=303)
    form = await request.form()
    if form.get("bind_req"):
        return render(request, "notice", {"heading": "Binding isn't available online",
                                          "rows": [("Outcome", "Nothing was bound"),
                                                   ("Next step", "Ask for an indication, then call your underwriter")]},
                      status=403)
    if form.get("ind_only") != "Y":
        return review_page(request, ref, data, "Online requests are indications only: tick the box to confirm.",
                           status=422)
    decision = carrier().decide(data["risk"])
    reference = f"{carrier().prefix}-{ref.upper()}"
    result = {**decision.model_dump(), "reference": reference,
              "valid_through": (utc_now() + timedelta(days=config.QUOTE_VALID_DAYS)).date().strftime("%m/%d/%Y")}
    with Session(get_engine()) as db:
        db.add(PortalSubmission(carrier=SLUG, reference=reference, received_json=json.dumps(data["risk"]),
                                status=decision.status, premium=decision.premium, reason=decision.reason,
                                decision_json=json.dumps(result)))
        db.commit()
    store(row, {**data, "result": result}, 3)
    return RedirectResponse(f"/{SLUG}/ind/{ref}/indication", status_code=303)


@router.get(f"/{SLUG}/ind/{{ref}}/indication", response_class=HTMLResponse)
def indication_page(request: Request, ref: str):
    _, row, data, stop = indication(request, ref)
    if stop or (stop := at_stage(ref, row, 3)):
        return stop
    return render(request, "indication", {"ref": ref, "r": data["result"]})


@router.get(f"/{SLUG}/ind/{{ref}}/bind", response_class=HTMLResponse)
def bind(request: Request, ref: str):
    return render(request, "notice", {"heading": "Binding isn't available online",
                                      "rows": [("Outcome", "Nothing was bound"),
                                               ("Next step", "Call your underwriter to bind")]}, status=403)
