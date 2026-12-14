"""
/ops: what the app is doing, in public. One row per web request with its LLM
calls and portal steps, plus today's totals.

Metadata only (routes, timings, token counts, costs, error types). No message
text, document text or field values: visitors may type real data.
"""

from datetime import timedelta
from statistics import quantiles
from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from sqlmodel import Session, col, select

from app import config
from app.db import LLMCall, PortalStep, Trace, get_engine, utc_now
from app.llm import is_eval
from app.web import templates

router = APIRouter()
PAGE_SIZE = 100


def percentile(values: list[int], p: int) -> Optional[int]:
    if not values:
        return None
    if len(values) == 1:
        return values[0]
    return round(quantiles(values, n=100, method="inclusive")[p - 1])


def ops_data(errors_only: bool = False, route: str = "", submission: str = "") -> dict:
    now = utc_now()
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    with Session(get_engine()) as db:
        query = select(Trace).order_by(col(Trace.created_at).desc()).limit(PAGE_SIZE)
        if errors_only:
            query = query.where((Trace.status_code >= 500) | (Trace.error.is_not(None)))
        if route:
            query = query.where(Trace.route == route)
        if submission:
            query = query.where(Trace.submission_id == submission)
        traces = db.exec(query).all()
        ids = [t.id for t in traces]

        calls = db.exec(select(LLMCall).where(col(LLMCall.trace_id).in_(ids))).all() if ids else []
        steps = db.exec(select(PortalStep).where(col(PortalStep.trace_id).in_(ids))
                        .order_by(PortalStep.id)).all() if ids else []

        day = db.exec(select(LLMCall).where(LLMCall.created_at >= day_start)).all()
        site_calls = [c for c in day if not is_eval(c.session_id)]
        last_day = db.exec(select(Trace).where(Trace.created_at >= now - timedelta(hours=24))).all()
        routes = sorted(db.exec(select(Trace.route).distinct()).all())

    by_trace: dict[str, dict] = {}
    for c in calls:
        t = by_trace.setdefault(c.trace_id, {"calls": [], "steps": []})
        t["calls"].append(c)
    for s in steps:
        by_trace.setdefault(s.trace_id, {"calls": [], "steps": []})["steps"].append(s)

    rows = []
    for t in traces:
        extra = by_trace.get(t.id, {"calls": [], "steps": []})
        rows.append({
            "trace": t, "calls": extra["calls"], "steps": extra["steps"],
            "tokens_in": sum(c.input_tokens for c in extra["calls"]),
            "tokens_out": sum(c.output_tokens for c in extra["calls"]),
            "cost": sum(c.cost_usd for c in extra["calls"]),
            "llm_errors": sum(not c.success for c in extra["calls"]),
        })

    api = [t.latency_ms for t in last_day if t.route.startswith("/api/")]
    return {
        "rows": rows,
        "routes": routes,
        "today": {
            "spend": sum(c.cost_usd for c in site_calls),
            "cap": config.DAILY_COST_CAP_USD,
            "llm_calls": len(site_calls),
            "llm_failures": sum(not c.success for c in site_calls),
            "tokens_in": sum(c.input_tokens for c in site_calls),
            "tokens_out": sum(c.output_tokens for c in site_calls),
        },
        "day": {
            "requests": len(last_day),
            "errors": sum(t.status_code >= 500 or t.error is not None for t in last_day),
            "p50": percentile(api, 50),
            "p95": percentile(api, 95),
        },
        "model": config.PRODUCTION_MODEL,
    }


@router.get("/ops", response_class=HTMLResponse)
def ops_page(request: Request, errors: bool = False, route: str = "", submission: str = ""):
    data = ops_data(errors, route, submission)
    return templates.TemplateResponse(request, "ops.html", {
        "active": "ops", **data, "errors_only": errors, "route": route, "submission": submission})
