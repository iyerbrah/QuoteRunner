"""Tests for the proof pages: the architecture diagram on How it's built, and the /replay page
with its recording."""

import html
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import main
from app.carriers import CARRIERS
from app.routes import pages, replay

client = TestClient(main.app)
ROOT = Path(__file__).resolve().parent.parent


# --- How it's built: the diagram ---------------------------------------------------
def test_the_architecture_diagram_is_inline_and_accessible():
    page = client.get("/how-it-works").text
    svg = page[page.index("<svg class=\"arch\""):page.index("</svg>", page.index("<svg class=\"arch\"")) + 6]
    assert 'role="img"' in svg and 'aria-labelledby="arch-title arch-desc"' in svg
    assert '<title id="arch-title">' in svg and '<desc id="arch-desc">' in svg
    text = html.unescape(svg)
    for stage in ["Documents in", "Cited extraction", "Owner gap-fill chat", "Broker review and approval gate",
                  "Appetite rules", "Advice memo", "Portal agent", "Quotes and sanity checks", "Broker sign-off",
                  "Client proposal PDF", "Audit trail", "LLM call log", "/ops"]:
        assert stage in text, stage


def test_the_diagram_is_one_file_shared_with_the_readme():
    assert pages.ARCHITECTURE == ROOT / "docs" / "architecture.svg"
    svg = pages.ARCHITECTURE.read_text()
    assert svg.startswith("<svg") and 'xmlns="http://www.w3.org/2000/svg"' in svg
    assert "#2446a6" in svg                      # Carbon marks the agent's steps (docs/DESIGN.md)
    assert "<script" not in svg.lower()          # it goes into the page as markup


def test_how_its_built_links_to_the_replay_evals_and_ops():
    page = client.get("/how-it-works").text
    for href in ('href="/replay"', 'href="/evals"', 'href="/ops"'):
        assert href in page


# --- Watch it work: the replay -----------------------------------------------------
def test_the_replay_page_loads_and_says_where_the_recording_came_from():
    res = client.get("/replay")
    assert res.status_code == 200
    page = html.unescape(res.text)
    assert "Watch it work" in page and "Golden Kitchen" in page
    assert 'src="/static/replay.js?v=' in page and 'src="/static/run.js?v=' in page
    assert 'data-src="/static/replay/golden-kitchen.json?v=' in page
    assert "Reconstructed, not a live recording." not in page          # it is a real run now
    assert "Recorded</span> from a local run on 2026-12-14, gpt-6-luna." in page
    for control in ("replay-play", "replay-back", "replay-next", "replay-restart"):
        assert f'id="{control}"' in page
    assert client.get("/static/replay/golden-kitchen.json").status_code == 200
    assert client.get("/static/replay.js").status_code == 200


def test_the_recording_is_valid_and_ordered():
    rec = replay.load("golden-kitchen")
    assert rec.recorded is True and rec.provenance.startswith("recorded from a local run")
    times = [b.t for b in rec.beats]
    assert times == sorted(times) and times[0] == 0
    assert all((b.caption is None) != (b.step is None) for b in rec.beats)    # one thing per beat
    stages = [b.caption.stage for b in rec.beats if b.caption]
    assert stages == list(range(1, rec.stages + 1))                         # every stage, in order
    steps = [b.step for b in rec.beats if b.step]
    assert [s.seq for s in steps] == list(range(1, len(steps) + 1))
    assert steps[-1].kind == "done" and steps[-1].carrier is None


def test_the_recording_shows_what_a_visitor_should_see():
    rec = replay.load("golden-kitchen")
    steps = [b.step for b in rec.beats if b.step]
    kinds = {s.kind for s in steps}
    assert {"login", "map", "fill", "recover", "fallback", "result"} <= kinds
    assert any("503" in s.text for s in steps if s.kind == "recover")
    assert {s.carrier for s in steps if s.carrier} == set(CARRIERS)          # the broker sent to all six
    # Mapping lines are names only, "portal label → our field": never a value.
    for s in steps:
        if s.kind == "map":
            label, ours = s.text.split(" → ")
            assert re.fullmatch(r"[a-z0-9_]+", ours)       # our side is a field name, never a value
    captions = [b.caption for b in rec.beats if b.caption]
    assert any(c.chat for c in captions)                    # the owner chat
    assert any(c.flags for c in captions)                   # the memo's flags
    assert any("approve" in c.title.lower() for c in captions)


def test_the_recording_matches_the_real_carriers_and_appetite():
    """The portal lines are the real feed's; the appetite caption must agree with the real rules."""
    from app.agent import appetite
    from app.carriers import CARRIERS
    rec = replay.load("golden-kitchen")
    steps = [b.step for b in rec.beats if b.step and b.step.carrier]
    for s in steps:
        assert s.carrier_name == CARRIERS[s.carrier].name
    answers = {"industry_category": "restaurant", "state": "MT", "num_employees": 9, "annual_revenue_usd": 620000,
               "years_in_business": 26, "prior_claims_3yr": 3, "serves_alcohol": True, "has_deep_fryers": True}
    sent = {m.carrier_name for m in appetite.match(answers) if m.decision == "send"}
    caption = next(b.caption for b in rec.beats if b.caption and b.caption.stage == 5)
    assert {name for name, decision, _ in caption.facts if decision == "send"} == sent
    assert {s.carrier_name for s in steps if s.kind == "result" and s.status == "quoted"} == sent
    # Every carrier the rules skipped declined or doesn't write the business: no quote lost by a skip.
    skipped = {CARRIERS[s.carrier].name: s.status for s in steps if s.kind == "result"}
    assert all(status in ("declined", "not_offered") for name, status in skipped.items() if name not in sent)
