"""The submission agent in a real headless Chromium, against the portals on a local server.

Skipped where no browser can start (CI installs one: playwright install chromium).
The rest of the suite drives the same loop over HTTP."""

import pytest

from app import llm
from app.agent import submit_browser
from evals import quotes
from fakes import FakeLLM


def chromium_available() -> bool:
    try:
        driver = submit_browser.PlaywrightDriver("http://127.0.0.1:9")
        driver.close()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not chromium_available(), reason="no Chromium for Playwright here")


def test_a_roofer_through_every_portal_in_a_browser(monkeypatch):
    monkeypatch.setattr(llm, "chat", FakeLLM())
    answers = quotes.applications_from_truth([4])[0]["answers"]     # the Pioneer Roofing sample
    with quotes.local_server() as base:
        results = {r.carrier: r for r in submit_browser.submit_all(
            ["granite", "harborline", "ridgeline", "lakeside"], answers,
            lambda: submit_browser.PlaywrightDriver(base), retry_deductible_max=2500)}
    assert results["harborline"].status == "quoted"
    assert any("Signed in again" in x for x in results["granite"].recovered)     # its session expired
    assert any("503" in x for x in results["harborline"].recovered)              # its flaky page
    assert results["lakeside"].status == "not_offered"
    for r in results.values():
        assert r.status != "error", (r.carrier, r.reason)
        assert all(r.sources[k] in answers for k in r.sent)
