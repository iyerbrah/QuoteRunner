"""
The web app. Routes live in app/routes/; this file wires them together and
adds what every request gets:

  - a trace id, so its LLM calls and portal steps can be shown on /ops
  - the visitor's broker workspace (an id in an HTTP-only cookie), so their
    submissions survive a reload

  GET /healthz   liveness for systemd, deploy.sh and uptime monitors: database
                 reachable, plus the pinned model and the running commit

Run locally:  .venv/bin/uvicorn app.main:app --reload
"""

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from sqlalchemy import text
from sqlmodel import Session

from app import config, tracing
from app.db import Trace, get_engine
from app.routes import advice, broker, evals, ops, pages, portals, replay, run, ui, unseen_portal
from app.version import COMMIT
from app.web import HERE, WORKSPACE_COOKIE, not_found

log = logging.getLogger("quoterunner")

# No auto-generated /docs or /openapi.json: a public demo doesn't need an API browser.
app = FastAPI(title="QuoteRunner", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")



@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    """A page that doesn't exist gets the site's own 404 page; the API keeps JSON errors."""
    if exc.status_code == 404 and not request.url.path.startswith(("/api/", "/static/")):
        return not_found(request, "There's no page at this address.")
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))


UNTRACED = ("/static", "/healthz", "/favicon")  # too frequent and too boring for /ops
WORKSPACE_MAX_AGE = 90 * 24 * 3600


def _save_trace(trace: Trace) -> None:
    try:
        with Session(get_engine()) as db:
            db.add(trace)
            db.commit()
    except Exception:  # tracing must never break the request it describes
        log.exception("Couldn't save trace %s", trace.id)


@app.middleware("http")
async def trace_and_workspace(request: Request, call_next):
    workspace = request.cookies.get(WORKSPACE_COOKIE)
    new_workspace = not (workspace and len(workspace) == 32 and workspace.isalnum())
    if new_workspace:
        workspace = uuid.uuid4().hex
    request.state.workspace_id = workspace

    trace_id = uuid.uuid4().hex
    token = tracing.trace_id.set(trace_id)
    sub_token = tracing.submission_id.set(None)
    start = time.perf_counter()
    status, error = 500, None
    try:
        response = await call_next(request)
        status = response.status_code
    except Exception as e:
        error = type(e).__name__
        raise
    finally:
        path = request.url.path
        if not path.startswith(UNTRACED):
            route = request.scope.get("route")
            _save_trace(Trace(id=trace_id, method=request.method, route=getattr(route, "path", path),
                              status_code=status, latency_ms=round((time.perf_counter() - start) * 1000),
                              workspace_id=workspace, error=error,
                              submission_id=getattr(request.state, "submission_id", None)))
        tracing.trace_id.reset(token)
        tracing.submission_id.reset(sub_token)

    if new_workspace:
        response.set_cookie(WORKSPACE_COOKIE, workspace, max_age=WORKSPACE_MAX_AGE, httponly=True,
                            samesite="lax", secure=request.url.scheme == "https")
    response.headers["X-Trace-Id"] = trace_id
    return response


@app.get("/healthz")
def healthz():
    """The app is up and can reach its database. No LLM call."""
    with Session(get_engine()) as db:
        db.exec(text("SELECT 1"))
    return {"status": "ok", "model": config.PRODUCTION_MODEL, "commit": COMMIT}


# unseen_portal before portals: its /portals/bramblecote/... deep link must win over the shared routes.
for module in (broker, pages, evals, ops, unseen_portal, portals, advice, run, ui, replay):
    app.include_router(module.router)
