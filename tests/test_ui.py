"""Lane 3's interface: human labels, the run theatre page, the memo column, the owner page
and the client proposal PDF. The model is faked (the reference reader), and the advice memo
is a stand-in, so these tests don't depend on lane 1's module being there."""

import html
import io
import sys
import types

import pdfplumber
import pytest

import app.agent
from app import web
from app.agent import proposal
from app.agent.workflow import SubmissionState
from test_broker import approved, client, create  # noqa: F401  (client is a fixture)


# ---------------------------------------------------------------------------
# Labels: no raw enums, no exception class names
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("raw, shown", [("needs_info", "Needs info"), ("ready_for_review", "Ready for review"),
                                        ("quoted", "Quoted"), ("not_offered", "Not offered"),
                                        ("partial", "Partly quoted"), ("something_new", "Something new"),
                                        (None, "")])
def test_status_labels(raw, shown):
    assert web.humanize(raw) == shown


def test_audit_trail_actors_are_named():
    assert web.actor("carrier:granite") == "Granite Mutual"
    assert web.actor("agent") == "agent" and web.actor("carrier:nope") == "Nope"


def test_industry_labels():
    assert web.industry("restaurant") == "Restaurant"
    assert web.industry("roofing") == "Roofing contractor"
    assert web.industry("food_truck") == "Food truck"


@pytest.mark.parametrize("raw, shown", [
    ("The submission agent stopped (TimeoutError).", "The submission agent stopped."),
    ("Stopped (playwright._impl._errors.TimeoutError)", "Stopped"),
    ("Budget hit (BudgetExceeded)", "Budget hit"),
    ("Premium $8,880 (annual)", "Premium $8,880 (annual)"),
])
def test_friendly_strips_exception_class_names(raw, shown):
    assert web.friendly(raw) == shown


def test_the_browser_gets_the_same_labels():
    assert web.templates.env.globals["status_labels"]["needs_info"] == "Needs info"
    assert web.templates.env.globals["status_labels"]["industry:restaurant"] == "Restaurant"


def test_the_desk_shows_human_statuses(client):
    create(client, "restaurant")
    page = client.get("/queue").text
    assert ">Needs info<" in page and ">needs info<" not in page and ">needs_info<" not in page


def test_the_review_page_shows_the_industry_as_a_word(client):
    view = create(client, "restaurant")
    page = client.get(f"/submissions/{view['id']}").text
    assert ">Restaurant<" in page
    assert "play the owner" not in page and "know better" not in page


def test_the_approval_says_when(client):
    view = approved(client, "restaurant")
    page = html.unescape(client.get(f"/submissions/{view['id']}").text)
    assert "Approved by you at " in page and "Nothing goes to a carrier before this." in page


# ---------------------------------------------------------------------------
# The run theatre
# ---------------------------------------------------------------------------
def test_the_run_page_has_a_lane_per_chosen_carrier(client):
    view = approved(client, "restaurant")
    chosen = [c for c in view["carriers"] if c["chosen"]]
    res = client.get(f"/submissions/{view['id']}/run")
    assert res.status_code == 200
    page = res.text
    assert page.count('<section class="lane') == len(chosen)
    for c in chosen:
        assert f'data-carrier="{c["slug"]}"' in page and html.escape(c["name"]) in page
    assert '<script src="/static/run.js"></script>' in page
    assert 'data-feed="1"' in page


def test_the_run_page_needs_an_approved_submission_in_this_workspace(client):
    from fastapi.testclient import TestClient

    from app.main import app
    view = create(client, "restaurant")
    res = client.get(f"/submissions/{view['id']}/run", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == f"/submissions/{view['id']}"
    assert TestClient(app).get(f"/submissions/{view['id']}/run").status_code == 404


def test_run_js_is_served_and_reusable():
    from fastapi.testclient import TestClient

    from app.main import app
    js = TestClient(app).get("/static/run.js").text
    assert "window.Theatre" in js and "EventSource" in js and "/run${since()}" in js
    css = TestClient(app).get("/static/qr.css").text
    assert "prefers-reduced-motion" in css and "aspect-ratio: 4 / 3" in css


# ---------------------------------------------------------------------------
# The memo column and the client proposal
# ---------------------------------------------------------------------------
class FakeMemo:
    def __init__(self, approved):
        self.data = {
            "flags": [
                {"code": "liquor_liability", "group": "coverage", "severity": "high",
                 "title": "Serves alcohol: quote liquor liability separately",
                 "detail": "General liability usually excludes liquor liability.", "basis": "Serves alcohol: Yes"},
                {"code": "quote_expires_before_effective", "group": "quote", "severity": "medium",
                 "title": "A quote expires early", "detail": "Ask for a later expiry.", "basis": "Valid until 01/13/2027"},
            ],
            "recommendation": {"carrier": "granite", "carrier_name": "Granite", "reasons": ["Lowest premium", "Check first: expires early"]},
            "exclusion_notes": {}, "coverage": [], "note": "Call before Friday.", "dismissed": [],
            "approved": approved, "approved_at": "2026-12-14T10:00:00" if approved else None,
        }

    def model_dump(self):
        return self.data


@pytest.fixture
def advice(monkeypatch):
    """A stand-in for app.agent.advice; .approved decides whether the broker signed off."""
    fake = types.ModuleType("app.agent.advice")
    fake.approved = False
    fake.build_memo = lambda state: FakeMemo(fake.approved)
    monkeypatch.setitem(sys.modules, "app.agent.advice", fake)
    monkeypatch.setattr(app.agent, "advice", fake, raising=False)
    return fake


def test_memo_for_is_none_without_the_advice_module(monkeypatch):
    monkeypatch.setitem(sys.modules, "app.agent.advice", None)       # import fails
    monkeypatch.delattr(app.agent, "advice", raising=False)
    assert web.memo_for(SubmissionState()) is None


def test_memo_for_builds_the_memo(advice):
    memo = web.memo_for(SubmissionState())
    assert memo["recommendation"]["carrier_name"] == "Granite"


def test_the_proposal_needs_the_brokers_sign_off(client, advice):
    view = approved(client, "restaurant")
    res = client.get(f"/submissions/{view['id']}/proposal.pdf")
    assert res.status_code == 409 and "Sign off the broker memo first" in res.text
    page = client.get(f"/submissions/{view['id']}").text
    # The button is there for memo.js's sign-off to reveal, but hidden until then.
    assert 'proposal.pdf" data-proposal-link hidden>' in page


def quoted_state() -> SubmissionState:
    state = SubmissionState()
    state.answers.update({"business_name": "Golden Kitchen", "limit_per_occurrence": 1_000_000,
                          "limit_aggregate": 2_000_000, "deductible": 1000})
    state.quotes = [
        {"carrier": "granite", "carrier_name": "Granite", "status": "quoted", "premium": 8880,
         "limit_per_occurrence": 1_000_000, "limit_aggregate": 2_000_000, "deductible": 1000,
         "exclusions": ["Liquor liability"], "notes": [], "expires_on": "02/13/2027", "reference": "GR-1"},
        {"carrier": "harborline", "carrier_name": "Harborline", "status": "declined", "reason": "Too many claims"},
    ]
    return state


def test_proposal_pdf_has_the_options_recommendation_gaps_and_next_steps():
    body = proposal.proposal_pdf("Golden Kitchen", quoted_state(), FakeMemo(True))
    assert body.startswith(b"%PDF")
    with pdfplumber.open(io.BytesIO(body)) as pdf:
        text = "\n".join(p.extract_text() for p in pdf.pages)
    assert "Prepared for Golden Kitchen" in text
    assert "Granite" in text and "$8,880" in text and "02/13/2027" in text and "Liquor liability" in text
    assert "Our recommendation: Granite" in text and "Lowest premium" in text
    assert "Serves alcohol: quote liquor liability separately" in text
    assert "A quote expires early" not in text and "expires early" not in text   # broker-only checks
    assert "Call before Friday." in text and "Next steps" in text and "Harborline" not in text


def test_a_dismissed_gap_is_left_out():
    memo = FakeMemo(True)
    memo.data["dismissed"] = ["liquor_liability"]
    with pdfplumber.open(io.BytesIO(proposal.proposal_pdf("Golden Kitchen", quoted_state(), memo))) as pdf:
        text = "\n".join(p.extract_text() for p in pdf.pages)
    assert "liquor liability separately" not in text and "None found" in text


def test_the_proposal_route_after_sign_off(client, advice, monkeypatch):
    view = approved(client, "restaurant")
    from app.routes import broker, ui
    monkeypatch.setattr(ui, "state_of", lambda row: quoted_state())
    advice.approved = True
    res = client.get(f"/submissions/{view['id']}/proposal.pdf")
    assert res.status_code == 200 and res.headers["content-type"] == "application/pdf"
    assert "proposal.pdf" in res.headers["content-disposition"]
    monkeypatch.setattr(broker, "state_of", lambda row: quoted_state())
    page = client.get(f"/submissions/{view['id']}/compare").text
    assert f'href="/submissions/{view["id"]}/proposal.pdf" data-proposal-link >' in page   # shown


# ---------------------------------------------------------------------------
# The owner's page: no site nav, no footer, no model name
# ---------------------------------------------------------------------------
def test_the_owner_page_is_just_the_mark_the_business_and_the_chat(client):
    view = create(client, "restaurant")
    page = client.get(view["owner"]["url"]).text
    assert 'class="docket"' in page and html.escape(view["name"]) in page and 'id="owner-chat"' in page
    assert 'aria-label="Main"' not in page and "Built by" not in page and "hood-toggle" not in page
    assert web.config.PRODUCTION_MODEL not in page


# ---------------------------------------------------------------------------
# Carrier follow-ups (lane 2's partial) on the review page and the owner page
# ---------------------------------------------------------------------------
def test_a_carriers_question_shows_on_review_and_on_the_owner_page(client):
    from fastapi.testclient import TestClient

    from app.main import app
    from test_followups import forget
    sid = approved(client, "restaurant")["id"]
    forget(sid, "years_in_business")
    view = client.post(f"/api/submissions/{sid}/submit").json()
    question = html.escape(view["followups"][0]["question"])
    review = client.get(f"/submissions/{sid}").text
    assert 'class="followups"' in review and question in review
    owner = TestClient(app).get(view["owner"]["url"]).text
    assert 'class="followups"' in owner and question in owner and "Send to your broker" in owner


# ---------------------------------------------------------------------------
# The evals page reads the newer reports (numbers come from the files)
# ---------------------------------------------------------------------------
def test_evals_shows_the_unseen_advice_and_owner_case_reports():
    import json

    from fastapi.testclient import TestClient

    from app import eval_reports
    from app.main import app
    page = html.unescape(TestClient(app).get("/evals").text)
    unseen = eval_reports.unseen_report()
    advice = web.latest_report("advice")
    cases = web.latest_report("owner-cases")
    assert unseen and advice and cases
    assert "A portal the agent has never seen (E6)" in page
    assert f"{unseen['summary']['statuses_as_the_rules_dictate']}/{unseen['summary']['packets']}" in page
    assert f"{advice['summary']['true_positives']}/{advice['summary']['n_expected']}" in page
    assert f"{cases['summary']['passed']}/{cases['summary']['cases']}" in page
    for miss in (r for r in cases["results"] if not r["passed"]):     # misses are shown, not hidden
        assert miss["case"] in page and miss["problem"] in page
    assert json.loads((eval_reports.REPORTS_DIR / "owner-cases-1.json").read_text())   # the file it read


def test_latest_report_is_none_without_files(tmp_path, monkeypatch):
    from app import eval_reports
    monkeypatch.setattr(eval_reports, "REPORTS_DIR", tmp_path)
    assert web.latest_report("advice") is None


def test_iso_utc_adds_z_only_when_there_is_no_offset():
    assert web.iso_utc("2026-12-14T09:48:21+00:00") == "2026-12-14T09:48:21+00:00"
    assert web.iso_utc("2026-12-14T09:48:21") == "2026-12-14T09:48:21Z"


def test_hhmm_never_leaves_an_empty_time():
    assert web.hhmm("2026-12-14T09:48:21.1+00:00") == "09:48"
    assert web.hhmm("") == "" and web.hhmm(None) == ""


def test_site_js_reveals_the_proposal_on_memo_sign_off():
    from fastapi.testclient import TestClient

    from app.main import app
    js = TestClient(app).get("/static/site.js").text
    assert '"memo:change"' in js and "[data-proposal-link]" in js


def test_the_desk_links_to_the_replay(client):
    page = client.get("/").text
    assert 'href="/replay"' in page and "Watch it work" in page
    assert client.get("/replay").status_code == 200


def test_the_proposal_says_when_a_quote_runs_out_before_the_policy_starts():
    state = quoted_state()
    state.answers["effective_date"] = "2027-01-24"
    state.quotes[0]["expires_on"] = "01/13/2027"
    memo = FakeMemo(True)
    memo.data["flags"].append({"code": "quote_expires_before_effective", "id": "quote_expires_before_effective:granite",
                               "group": "quote", "severity": "high", "carrier": "granite",
                               "title": "Granite: valid until 01/13/2027", "detail": "", "basis": ""})
    text = pdf_text(proposal.proposal_pdf("Golden Kitchen", state, memo))
    assert ("This quote is valid until 01/13/2027, before the policy would start on 01/24/2027; "
            "your broker will ask the carrier for a later expiry.") in " ".join(text.split())
    assert "Your broker asks Granite to extend its quote past 01/24/2027." in " ".join(text.split())
    memo.data["dismissed"] = ["quote_expires_before_effective:granite"]
    assert "later expiry" not in pdf_text(proposal.proposal_pdf("Golden Kitchen", state, memo))


def pdf_text(body: bytes) -> str:
    with pdfplumber.open(io.BytesIO(body)) as pdf:
        return "\n".join(p.extract_text() for p in pdf.pages)


def test_six_or_more_lanes_go_three_to_a_row(client, monkeypatch):
    from app.agent.workflow import SubmissionState as State
    from app.routes import ui
    view = approved(client, "restaurant")
    six = State(approved=True, carriers=["granite", "harborline", "lakeside", "ridgeline", "prairie", "bramblecote"])
    monkeypatch.setattr(ui, "state_of", lambda row: six)
    assert 'class="lanes many"' in client.get(f"/submissions/{view['id']}/run").text
