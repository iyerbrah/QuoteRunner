"""Tests for the site's shared layout, the broker home and the How it works page."""

import html

import pytest
from fastapi.testclient import TestClient

from app import eval_reports, main

client = TestClient(main.app)
PAGES = ["/", "/queue", "/how-it-works", "/evals", "/evals/runs/4/1", "/evals?run=999", "/ops", "/nope"]


@pytest.mark.parametrize("path", PAGES)
def test_every_page_has_the_shared_header_and_footer(path):
    page = client.get(path).text
    assert 'href="/queue"' in page and 'href="/how-it-works"' in page and 'href="/evals"' in page
    assert "Broker desk" in page and "How it's built" in html.unescape(page)
    assert 'class="docket"' in page and "brand-mark" not in page       # our own mark, no "QR" pill
    assert "Demo · fictional businesses and carriers · nothing is bound" in page
    assert 'id="hood-toggle"' in page
    assert 'Built by <a href="https://ramiyer.tech">Ram Iyer</a>' in page
    assert 'href="https://github.com/iyerbrah/QuoteRunner"' in page
    assert "please don't upload real documents" in html.unescape(page).lower()


def test_the_home_page_is_the_broker_desk():
    page = html.unescape(client.get("/").text)
    assert "A broker's submission agent" in page
    assert 'data-sample="roofing"' in page and 'id="upload"' in page


def test_how_it_works_explains_the_steps():
    res = client.get("/how-it-works")
    assert res.status_code == 200
    page = html.unescape(res.text)
    assert "The model reads." in page and "A broker approves." in page
    assert page.count("<li><h3>") == 7             # the seven steps
    assert 'aria-current="page"' in page          # its nav link is marked current


def test_how_it_works_without_eval_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(eval_reports, "REPORTS_DIR", tmp_path)
    page = client.get("/how-it-works").text
    assert "Measured, not guessed" not in page   # the stats section is left out, not broken
    assert "Built with" in page


def test_evals_page_shows_the_model_choice():
    page = html.unescape(client.get("/evals").text)
    selection = eval_reports.model_selection()
    assert selection["chosen"]["model"] in page and "pinned" in page


def test_favicon_is_served():
    assert client.get("/static/favicon.svg").status_code == 200
