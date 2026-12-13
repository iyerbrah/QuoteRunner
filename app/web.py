"""Shared web helpers: the template engine, error responses, who's asking."""

from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from app import config, limits
from app.agent.intake import label

HERE = Path(__file__).parent
WORKSPACE_COOKIE = "qr_ws"

templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["pct"] = lambda x, digits=0: f"{x * 100:.{digits}f}%"
templates.env.filters["label"] = label
templates.env.filters["usd"] = lambda x, digits=0: "—" if x is None else f"${x:,.{digits}f}"
templates.env.globals["label"] = label
templates.env.globals["site_url"] = config.SITE_URL
templates.env.globals["production_model"] = config.PRODUCTION_MODEL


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
