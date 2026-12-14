"""The explainer page. (The broker desk at / is in broker.py.)

  GET  /how-it-works    how the agent works, with the latest eval numbers
"""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app import eval_reports
from app.web import templates

router = APIRouter()


@router.get("/how-it-works", response_class=HTMLResponse)
def how_it_works(request: Request):
    return templates.TemplateResponse(request, "how_it_works.html", {"active": "how", "h": eval_reports.headline()})
