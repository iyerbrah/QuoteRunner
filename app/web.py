"""Shared web helpers: the template engine, error responses, who's asking."""

import logging
import re
from pathlib import Path
from typing import Optional

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from app import config, limits
from app.version import COMMIT
from app.agent.intake import label

HERE = Path(__file__).parent
WORKSPACE_COOKIE = "qr_ws"
log = logging.getLogger("quoterunner")

# ---------------------------------------------------------------------------
# Human labels: the screen never shows a raw enum. The same map goes to the
# browser (layout.html puts it in window.QR_LABELS), so JS and Jinja agree.
# ---------------------------------------------------------------------------
STATUS_LABELS = {
    # a submission
    "needs_info": "Needs info", "ready_for_review": "Ready for review", "approved": "Approved",
    "submitting": "Submitting", "quoted": "Quoted", "declined": "Declined", "partial": "Partly quoted",
    "error": "Stopped",
    # a carrier's answer
    "not_offered": "Not offered", "skipped": "Skipped", "working": "Working", "waiting": "Waiting",
    # appetite
    "send": "Send", "skip": "Skip", "unsure": "Check first",
    # a claim
    "open": "Open", "closed": "Closed",
}
INDUSTRY_LABELS = {"roofing": "Roofing contractor", "daycare": "Daycare", "restaurant": "Restaurant",
                   "other": "Other"}


def humanize(value) -> str:
    """'needs_info' -> 'Needs info'; anything unknown gets the same treatment, never the raw enum."""
    if value is None:
        return ""
    text = str(value)
    if text in STATUS_LABELS:
        return STATUS_LABELS[text]
    text = text.replace("_", " ").strip()
    return text[:1].upper() + text[1:]


def industry(value) -> str:
    return INDUSTRY_LABELS.get(str(value), humanize(value)) if value else ""


def actor(value) -> str:
    """Who did it, in the audit trail: 'carrier:granite' -> 'Granite Mutual'; 'agent' stays 'agent'."""
    text = str(value or "")
    if text.startswith("carrier:"):
        from app.carriers import CARRIERS
        slug = text.split(":", 1)[1]
        return CARRIERS[slug].name if slug in CARRIERS else humanize(slug)
    return text


# "The agent stopped (TimeoutError)." -> "The agent stopped." Class names mean nothing to a broker.
_CLASS_NAME = re.compile(r"\s*\((?:[A-Za-z_.]+\.)?[A-Z][A-Za-z]*(?:Error|Exception|Exceeded|Timeout)\)")


def friendly(text) -> str:
    return _CLASS_NAME.sub("", str(text)) if text else ""


# ---------------------------------------------------------------------------
# The broker memo (lane 1's advice module), for the review and compare pages
# ---------------------------------------------------------------------------
def memo_for(submission) -> Optional[dict]:
    """The advice memo for a submission (its id or its SubmissionState), as a dict, or None
    when there is none to show. The page that calls this has already checked the workspace."""
    try:
        from app.agent import advice
    except ImportError:
        return None
    try:
        from app.agent.workflow import SubmissionState
        state = submission
        if not isinstance(submission, SubmissionState):
            from sqlmodel import Session

            from app.db import BrokerSubmission, get_engine
            with Session(get_engine()) as db:
                row = db.get(BrokerSubmission, str(submission))
                if row is None:
                    return None
                state = SubmissionState.model_validate_json(row.state_json)
        memo = advice.build_memo(state)
        return memo.model_dump() if hasattr(memo, "model_dump") else dict(memo)
    except Exception:
        log.exception("Couldn't build the broker memo")
        return None


def latest_report(prefix: str) -> Optional[dict]:
    """The newest committed eval report evals/reports/<prefix>-N.json, or None. The evals page
    reads every number from these files; none is typed into a template."""
    import json

    from app import eval_reports
    paths = [p for p in eval_reports.REPORTS_DIR.glob(f"{prefix}-*.json")
             if re.fullmatch(rf"{re.escape(prefix)}-\d+\.json", p.name)]
    if not paths:
        return None
    newest = max(paths, key=lambda p: int(p.stem.rsplit("-", 1)[1]))
    return json.loads(newest.read_text())


def iso_utc(value) -> str:
    """A <time datetime> value: stored times may or may not carry their offset; add Z only if not."""
    text = value.isoformat() if hasattr(value, "isoformat") else str(value or "")
    return text if re.search(r"(Z|[+-]\d\d:\d\d)$", text) else text + "Z"


def hhmm(value) -> str:
    """'2026-12-14T09:48:21+00:00' -> '09:48' (UTC as stored); '' if it isn't a time."""
    match = re.search(r"T(\d\d:\d\d)", str(value or ""))
    return match.group(1) if match else ""


templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["pct"] = lambda x, digits=0: f"{x * 100:.{digits}f}%"
templates.env.filters["label"] = label
templates.env.filters["usd"] = lambda x, digits=0: "—" if x is None else f"${x:,.{digits}f}"
templates.env.filters["status"] = humanize
templates.env.filters["industry"] = industry
templates.env.filters["friendly"] = friendly
templates.env.filters["actor"] = actor
templates.env.filters["iso_utc"] = iso_utc
templates.env.filters["hhmm"] = hhmm
templates.env.globals["label"] = label
templates.env.globals["site_url"] = config.SITE_URL
# Added to every /static URL, so a deploy never meets a stylesheet or script the CDN cached
# for the code before it (Cloudflare keeps /static files for hours).
templates.env.globals["asset_v"] = COMMIT
templates.env.globals["production_model"] = config.PRODUCTION_MODEL
templates.env.globals["status_labels"] = {**STATUS_LABELS, **{f"industry:{k}": v for k, v in INDUSTRY_LABELS.items()}}
templates.env.globals["memo_for"] = memo_for
templates.env.globals["latest_report"] = latest_report


def error(status_code: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status_code)


def not_found(request: Request, message: str) -> HTMLResponse:
    return templates.TemplateResponse(request, "not_found.html", {"message": message}, status_code=404)


def client_ip(request: Request) -> str:
    # The real visitor IP: nginx sets it from Cloudflare's CF-Connecting-IP, and uvicorn
    # (--proxy-headers) trusts X-Forwarded-For only from nginx on this machine.
    return request.client.host if request.client else "unknown"


def workspace_id(request: Request) -> str:
    """The visitor's broker workspace (set by the middleware in main.py)."""
    return request.state.workspace_id


def rate_limited(request: Request) -> bool:
    return limits.limited(client_ip(request), getattr(request.state, "workspace_id", None))
