"""The web app's shared behaviour, through FastAPI's test client: pages, link previews,
static files, and how the broker desk fails politely. The LLM is faked."""

import html
import re

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config, db, llm, main
from app.llm import BudgetExceeded

client = TestClient(main.app)


def test_static_files_are_served():
    for name in ("qr.css", "desk.js", "review.js", "owner.js", "portal.js", "site.js", "run.js", "favicon.svg"):
        assert client.get(f"/static/{name}").status_code == 200, name


def test_pages_have_link_preview_tags():
    pages = {"/": "Broker desk · QuoteRunner",
             "/how-it-works": "How it's built · QuoteRunner", "/evals": "Eval results · QuoteRunner"}
    for path, title in pages.items():
        page = client.get(path).text
        tags = dict(re.findall(r'<meta (?:property|name)="((?:og|twitter):[a-z:_]+)" content="([^"]*)"', page))
        assert html.unescape(tags["og:title"]) == title
        assert tags["og:url"] == f"https://quoterunner.ramiyer.tech{path}"
        assert tags["og:image"] == "https://quoterunner.ramiyer.tech/static/og.png"
        assert tags["og:description"] and tags["twitter:card"] == "summary_large_image"
    image = client.get("/static/og.png")
    assert image.status_code == 200 and image.headers["content-type"] == "image/png"


def test_the_old_consumer_chat_is_gone():
    assert client.post("/api/chat", json={"message": "hi"}).status_code in (404, 405)


def test_rate_limit_per_visitor(monkeypatch):
    monkeypatch.setattr(config, "RATE_LIMIT_PER_MINUTE", 2)
    codes = [client.post("/api/submissions", data={}).status_code for _ in range(3)]
    assert codes == [422, 422, 429]


@pytest.mark.parametrize("failure, status", [(BudgetExceeded("cap"), 503), (RuntimeError("boom"), 502)])
def test_a_failed_extraction_is_explained_and_saves_nothing(monkeypatch, failure, status):
    def broken(*args, **kwargs):
        raise failure
    monkeypatch.setattr(llm, "chat", broken)
    res = TestClient(main.app).post("/api/submissions", data={"sample": "roofing"})
    assert res.status_code == status and res.json()["error"]
    with Session(db.get_engine()) as s:
        assert s.exec(select(db.BrokerSubmission)).all() == []


def test_every_static_script_and_stylesheet_carries_the_commit():
    """Cloudflare caches /static for hours: without ?v=<commit>, a deploy would serve new pages
    with the previous deploy's CSS and JS."""
    import re
    from pathlib import Path
    from app.version import COMMIT
    from app.web import templates
    for page in Path("app/templates").rglob("*.html"):
        for ref in re.findall(r'/static/[\w\-/]+\.(?:css|js)[^"\']*', page.read_text()):
            assert "?v={{ asset_v }}" in ref, f"{page}: {ref}"
    assert templates.env.globals["asset_v"] == COMMIT


def test_the_landing_demo_is_a_silent_loop_that_waits_to_be_seen():
    """The hero video: muted, looping, inline on phones, never autoplay in the markup (site.js plays
    it only while visible, and not at all under prefers-reduced-motion), every file stamped."""
    from pathlib import Path
    page = Path("app/templates/queue.html").read_text()
    video = page[page.index("<video"):page.index("</video>")]
    for attr in ("muted", "loop", "playsinline", 'poster="/static/demo/run-poster.jpg?v={{ asset_v }}"'):
        assert attr in video
    assert "autoplay" not in video
    assert 'src="/static/demo/run.webm?v={{ asset_v }}"' in video and 'src="/static/demo/run.mp4?v={{ asset_v }}"' in video
    js = Path("app/static/site.js").read_text()
    assert "prefers-reduced-motion: reduce" in js and "IntersectionObserver" in js
    for name in ("run.webm", "run.mp4", "run-poster.jpg"):
        assert (Path("app/static/demo") / name).stat().st_size < 1_500_000
