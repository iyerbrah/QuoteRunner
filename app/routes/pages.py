"""The explainer page. (The broker desk at / is in broker.py.)

  GET  /how-it-works    how the agent is built: the architecture diagram, the steps,
                        and the latest eval numbers
"""

from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from markupsafe import Markup

from app import eval_reports
from app.web import templates

router = APIRouter()

# One diagram, two places: inline on this page and as an image in the README.
# It's our own file, so it is safe to put in the page as markup.
ARCHITECTURE = Path(__file__).resolve().parents[2] / "docs" / "architecture.svg"


def architecture_svg() -> Markup:
    return Markup(ARCHITECTURE.read_text())


@router.get("/how-it-works", response_class=HTMLResponse)
def how_it_works(request: Request):
    return templates.TemplateResponse(request, "how_it_works.html", {
        "active": "how", "h": eval_reports.headline(), "architecture": architecture_svg()})
