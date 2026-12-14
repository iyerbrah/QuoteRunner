"""The live run feed: steps in the database, the run loop reporting them, the JSON/SSE endpoints."""

import json

import pytest
from fastapi.testclient import TestClient

from app import config, llm
from app.agent import run_feed
from app.agent.submit_browser import HttpDriver, submit_to_carrier
from app.carriers import CARRIERS
from app.main import app
from app.routes import broker
from app.routes import run as run_routes
from evals.packets import build_packets
from evals.reference_docs import ReferenceDocReader
from fakes import FakeLLM
from test_broker import approved
from test_submit_browser import ROOFER


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(llm, "chat", ReferenceDocReader(build_packets(), fallback=FakeLLM()))
    monkeypatch.setattr(config, "SUBMIT_IN_BACKGROUND", False)
    monkeypatch.setattr(broker, "make_driver", lambda: HttpDriver(TestClient(app)))
    monkeypatch.setattr("app.routes.portals.time.sleep", lambda s: None)
    monkeypatch.setattr(run_routes, "POLL_SECONDS", 0)
    return TestClient(app)


class Collect:
    """A feed that keeps what it's told, to check what the run loop reports."""

    def __init__(self):
        self.steps = []

    def __call__(self, carrier, kind, text, status=None, shot_bytes=None):
        self.steps.append({"carrier": carrier, "kind": kind, "text": text, "status": status, "shot": shot_bytes})

    def kinds(self, carrier=None):
        return [s["kind"] for s in self.steps if carrier is None or s["carrier"] == carrier]


def test_steps_come_back_in_order_after_a_seq():
    first = run_feed.emit("sub1", None, "start", "Submitting to Granite.")
    second = run_feed.emit("sub1", "granite", "login", "Signed in.")
    run_feed.emit("other", "granite", "login", "Not this submission.")
    third = run_feed.emit("sub1", None, "done", "Done: 1 quote.", status="quoted")
    assert first < second < third
    steps = run_feed.steps("sub1", after=0)
    assert [s["kind"] for s in steps] == ["start", "login", "done"]
    assert steps[1]["carrier_name"] == CARRIERS["granite"].name and steps[0]["carrier_name"] == ""
    assert [s["seq"] for s in run_feed.steps("sub1", after=first)] == [second, third]
    assert run_feed.emit(None, None, "start", "an eval run: nothing written") is None
    with pytest.raises(ValueError):
        run_feed.emit("sub1", None, "explode", "not a kind")


def test_without_after_the_feed_starts_at_the_latest_run():
    run_feed.emit("sub1", None, "start", "First run.")
    run_feed.emit("sub1", None, "done", "Done.")
    latest = run_feed.emit("sub1", None, "start", "Second run.")
    run_feed.emit("sub1", "granite", "start", "Opening Granite's portal.")    # a carrier's start isn't a run's
    assert [s["seq"] for s in run_feed.steps("sub1")][0] == latest
    assert len(run_feed.steps("sub1", after=0)) == 4


def test_a_screenshot_is_saved_per_carrier_and_linked_from_its_step():
    feed = run_feed.Feed("sub1")
    feed("granite", "page", "Page 1 of 3", shot_bytes=b"\xff\xd8jpeg")
    feed("granite", "page", "Page 2 of 3", shot_bytes=b"\xff\xd8jpeg2")
    assert (run_feed.shots_dir("sub1") / "granite-2.jpg").read_bytes() == b"\xff\xd8jpeg2"
    assert run_feed.steps("sub1", after=0)[1]["shot"] == "/submissions/sub1/run/shots/granite-2.jpg"


def test_the_run_loop_reports_every_step(monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeLLM())
    monkeypatch.setattr("app.routes.portals.time.sleep", lambda s: None)
    feed = Collect()
    result = submit_to_carrier("ridgeline", ROOFER, HttpDriver(TestClient(app)), retry_deductible_max=5000, feed=feed)
    kinds = feed.kinds()
    assert kinds[0] == "start" and kinds[-1] == "result" and "login" in kinds and "fill" in kinds
    assert "retry" in kinds                                   # declined at $1,000, retried within the approved max
    assert feed.steps[-1]["status"] == result.status == "quoted" and "$" in feed.steps[-1]["text"]
    pages = [s["text"] for s in feed.steps if s["kind"] == "page"]
    assert pages[0].startswith("Page 1 of ")
    maps = [s["text"] for s in feed.steps if s["kind"] == "map"]
    assert maps and all(" → " in m for m in maps)
    assert any(m.endswith("→ business_name") for m in maps)
    assert not any(str(ROOFER["annual_revenue_usd"]) in m for m in maps)    # names only, never values


def test_recoveries_are_reported_in_plain_words(monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeLLM())
    monkeypatch.setattr("app.routes.portals.time.sleep", lambda s: None)
    granite, harborline = Collect(), Collect()
    submit_to_carrier("granite", ROOFER, HttpDriver(TestClient(app)), feed=granite)
    submit_to_carrier("harborline", ROOFER, HttpDriver(TestClient(app)), feed=harborline)
    assert any(s["kind"] == "recover" and "Signed in again" in s["text"] for s in granite.steps)
    assert any(s["kind"] == "recover" and s["text"] == "The portal returned an error (503). Tried again."
               for s in harborline.steps)


def test_a_driver_with_screenshots_gets_one_per_page(monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeLLM())

    class Camera(HttpDriver):
        def screenshot(self):
            return b"\xff\xd8shot"

    feed = Collect()
    submit_to_carrier("harborline", ROOFER, Camera(TestClient(app)), feed=feed)
    pages = [s for s in feed.steps if s["kind"] == "page"]
    assert pages and all(s["shot"] == b"\xff\xd8shot" for s in pages)
    assert all(s["shot"] is None for s in feed.steps if s["kind"] in ("map", "login", "fill"))


def test_a_broken_portal_is_reported_without_exception_names(monkeypatch):
    class Broken(HttpDriver):
        def goto(self, path):
            raise ConnectionResetError("boom")

    feed = Collect()
    result = submit_to_carrier("granite", ROOFER, Broken(TestClient(app)), feed=feed)
    assert result.status == "error" and "Error" not in result.reason
    assert feed.steps[-1]["kind"] == "result" and "ConnectionResetError" not in feed.steps[-1]["text"]


def sse_steps(text):
    return [json.loads(line[len("data: "):]) for line in text.splitlines() if line.startswith("data: ")]


def test_a_submission_streams_its_run_and_ends_with_done(client):
    view = approved(client, "restaurant")
    sid = view["id"]
    res = client.post(f"/api/submissions/{sid}/submit").json()
    assert res["run_url"] == f"/submissions/{sid}/run" and "carriers" in res    # still the view JSON

    with client.stream("GET", f"/submissions/{sid}/run/events") as stream:
        assert stream.headers["content-type"].startswith("text/event-stream")
        body = "".join(stream.iter_text())
    steps = sse_steps(body)
    assert steps[0]["kind"] == "start" and steps[0]["carrier"] is None
    assert steps[-1]["kind"] == "done" and steps[-1]["status"] == res["status"]
    assert steps[-1]["text"].startswith("Done: ")
    assert [s["seq"] for s in steps] == sorted(s["seq"] for s in steps)
    chosen = {c["slug"] for c in res["carriers"] if c["chosen"]}
    assert {s["carrier"] for s in steps if s["kind"] == "result"} == chosen

    poll = client.get(f"/api/submissions/{sid}/run").json()
    assert poll["status"] == res["status"] and [s["seq"] for s in poll["steps"]] == [s["seq"] for s in steps]
    assert client.get(f"/api/submissions/{sid}/run?after={steps[-2]['seq']}").json()["steps"] == [steps[-1]]


def test_the_feed_and_its_screenshots_stay_in_their_workspace(client):
    view = approved(client, "restaurant")
    sid = view["id"]
    run_feed.Feed(sid)("granite", "page", "Page 1 of 3", shot_bytes=b"\xff\xd8shot")
    shot = run_feed.steps(sid, after=0)[0]["shot"]
    ok = client.get(shot)
    assert ok.status_code == 200 and ok.headers["content-type"] == "image/jpeg" and ok.content == b"\xff\xd8shot"
    stranger = TestClient(app)
    assert stranger.get(shot).status_code == 404
    assert stranger.get(f"/api/submissions/{sid}/run").status_code == 404
    assert stranger.get(f"/submissions/{sid}/run/events").status_code == 404
    assert client.get(f"/submissions/{sid}/run/shots/..%2F..%2Fquoterunner.db").status_code == 404
    assert client.get(f"/submissions/{sid}/run/shots/granite-9.jpg").status_code == 404


def test_a_run_cut_off_without_done_still_ends_the_stream(client, monkeypatch):
    monkeypatch.setattr(run_routes, "QUIET_END", 0)
    view = approved(client, "restaurant")
    sid = view["id"]
    run_feed.emit(sid, None, "start", "Submitting.")
    run_feed.emit(sid, "granite", "login", "Signed in.")       # ...and then the server restarted
    steps = sse_steps(client.get(f"/submissions/{sid}/run/events").text)
    assert [s["kind"] for s in steps] == ["start", "login", "done"]
    assert "Exception" not in steps[-1]["text"]
