"""The bounded model fallback for unfamiliar portal pages, and the unseen portal it was built for.

The model is scripted (LLM mocked): the tests check what CODE does with its answers:
every action is checked against the page and the policy, values come only from the
approved application, and the fallback stops after a fixed number of steps.
"""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import db, llm, main
from app.agent import fallback
from app.agent.fallback import Action, check, view
from app.agent.submit_browser import HttpDriver, PageState, page_kind, submit_to_carrier
from evals import unseen_eval

ANSWERS = {"business_name": "Golden Kitchen", "industry_category": "restaurant", "state": "OH",
           "effective_date": "2027-02-01", "annual_revenue_usd": 1_800_000, "num_employees": 22,
           "years_in_business": 11, "prior_claims_3yr": 1, "alcohol_sales_pct": 20,
           "limit_per_occurrence": 1_000_000, "limit_aggregate": 2_000_000, "deductible": 1000}

REVIEW = """<h2>Review</h2><table><tr><th>Gross receipts (prior 12 mo.)</th><td>$1,800,000</td></tr></table>
<form method="post" action="/x/review">
  <label><input type="checkbox" name="ind_only" value="Y"> Bind request? No, indication only</label>
  <label><input type="checkbox" name="bind_req" value="Y"> Request binding on acceptance</label>
  <button type="submit">Request indication</button>
</form><a href="/x/bind">Bind now</a><a href="https://elsewhere.example/">Help</a>"""

RESULT = """<h2>Indication</h2><table>
<tr><th>Indication no.</th><td>BMI-ABC123</td></tr>
<tr><th>Indicated annual cost</th><td>$4,210</td></tr>
<tr><th>Each occurrence</th><td>$1,000,000</td></tr>
<tr><th>General aggregate</th><td>$2,000,000</td></tr>
<tr><th>Deductible</th><td>$1,000</td></tr>
<tr><th>Valid through</th><td>03/01/2027</td></tr>
<tr><th>Remarks</th><td>Subject to inspection</td></tr></table>
<a href="/x/bind">Request to bind this indication</a>"""


def refused(html, **action):
    return check(Action(**action), view(html))


# --- Checking the model's action ---------------------------------------------------
def test_a_button_that_is_not_on_the_page_is_refused():
    assert "no button or link" in refused(REVIEW, action="click", target="Get quote")
    assert refused(REVIEW, action="click", target="request  INDICATION") is None    # same words, any case


def test_bind_and_pay_are_never_clicked_even_when_present():
    assert "never allowed" in refused(REVIEW, action="click", target="Bind now")
    assert "never allowed" in refused(RESULT, action="click", target="Request to bind this indication")
    pay = '<form action="/p"><button type="submit">Pay deposit</button></form>'
    assert "never allowed" in refused(pay, action="click", target="Pay deposit")


def test_a_link_off_the_carriers_site_is_refused():
    assert "off the carrier's site" in refused(REVIEW, action="click", target="Help")


def test_only_checkboxes_that_keep_it_an_indication_are_ticked():
    assert refused(REVIEW, action="check", target="ind_only") is None
    assert "doesn't keep this an indication" in refused(REVIEW, action="check", target="bind_req")
    assert "no checkbox" in refused(REVIEW, action="check", target="agree_terms")


def test_a_radio_choice_must_be_one_of_the_pages_options():
    gate = """<form action="/g"><fieldset><legend>Which line?</legend>
      <label><input type="radio" name="line" value="cgl"> General liability</label>
      <label><input type="radio" name="line" value="bop"> Buy a package now</label></fieldset>
      <button type="submit">Continue</button></form>"""
    assert refused(gate, action="choose", target="line", option="cgl") is None
    assert "isn't one of the options" in refused(gate, action="choose", target="line", option="umbrella")
    assert "no choice" in refused(gate, action="choose", target="lines", option="cgl")
    assert "never allowed" in refused(gate, action="choose", target="line", option="bop")


def test_login_and_fill_need_the_right_boxes():
    assert "no sign-in form" in refused(REVIEW, action="login")
    assert "no boxes to fill" in refused(REVIEW, action="fill_form")
    sign_in = """<form action="/s"><label for="a">Producer ID</label><input id="a" name="pid">
      <label for="b">Access code</label><input id="b" name="code" type="password"><button type="submit">Go</button></form>"""
    assert refused(sign_in, action="login") is None


# --- Reading the result -------------------------------------------------------------
def test_the_premium_is_read_by_code_from_the_cell_next_to_the_named_label():
    from app.agent.submit import QuoteResult
    result = QuoteResult(carrier="bramblecote", carrier_name="Bramblecote Mutual", status="error")
    action = Action(action="read_result", premium_label="Indicated annual cost", reference_label="Indication no.")
    assert check(action, view(RESULT)) is None
    fallback.read(action, view(RESULT), result, lambda text: None)
    assert (result.status, result.premium, result.reference) == ("quoted", 4210, "BMI-ABC123")
    assert (result.limit_per_occurrence, result.limit_aggregate, result.deductible) == (1_000_000, 2_000_000, 1000)
    assert result.expires_on == "03/01/2027"


def test_a_premium_label_must_be_on_the_page_and_next_to_dollars():
    assert "no “Annual premium”" in refused(RESULT, action="read_result", premium_label="Annual premium")
    assert "isn't a dollar amount" in refused(RESULT, action="read_result", premium_label="Indication no.")
    assert "isn't a dollar amount" in refused(RESULT, action="read_result", premium_label="Valid through")


def test_a_page_still_asking_for_input_is_not_a_result():
    assert "still asks" in refused(REVIEW, action="read_result", premium_label="Gross receipts (prior 12 mo.)")


# --- The loop: scripted model --------------------------------------------------------
class Script:
    """Answers map_fields with the reference mapping and next_action from a script (or the reference)."""

    def __init__(self, actions=None):
        self.actions, self.seen = list(actions or []), []

    def __call__(self, messages, tools=None, tool_choice=None, model_role="agent", session_id=None, purpose=""):
        if tools[0]["function"]["name"] == "next_action":
            page = json.loads(messages[-1]["content"])
            self.seen.append((purpose, page))
            if self.actions:
                answer = self.actions.pop(0)
                return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(function=SimpleNamespace(
                    name="next_action", arguments=json.dumps(answer)))])
        return unseen_eval.reference_llm(messages, tools, tool_choice, model_role, session_id, purpose)


def client_driver():
    return HttpDriver(TestClient(main.app))


def test_the_unseen_portal_has_none_of_the_shared_conventions():
    driver = client_driver()
    page = driver.goto("/portals/bramblecote/quote/new")
    assert page.url.startswith("/bramblecote/gateway") and page_kind(page) == "unknown"
    for marker in ('id="result"', 'name="password"', 'name="attest"', 'id="portal-form"', "data-show-field"):
        assert marker not in page.html


def test_the_whole_unseen_portal_end_to_end(monkeypatch):
    script = Script()
    monkeypatch.setattr(llm, "chat", script)
    feed = []
    driver = client_driver()
    result = submit_to_carrier("bramblecote", ANSWERS, driver, feed=lambda *a, **k: feed.append(a))
    assert result.status == "quoted" and result.premium > 0 and result.reference.startswith("BMI-")
    # Every value sent came from the approved application, in the form's own format.
    assert result.sent["gross_rcpts"] == "1800000" and result.sent["prop_eff"] == "02/01/2027"
    assert all(result.sources[k] in ANSWERS for k in result.sent)
    with Session(db.get_engine()) as s:
        row = s.exec(select(db.PortalSubmission).where(db.PortalSubmission.carrier == "bramblecote")).one()
    assert row.premium == result.premium and row.reference == result.reference
    assert [purpose for purpose, _ in script.seen] == ["portal_fallback"] * 7
    assert [s["action"]["action"] for s in fallback.history(driver)] == [
        "login", "choose", "click", "fill_form", "check", "click", "read_result"]
    texts = [a[2] for a in feed if a[1] == "fallback"]
    assert "Unfamiliar page: pressed “Continue” (validated)" in texts
    assert any("ticked “Bind request? No, indication only”" in t for t in texts)


def test_a_refused_action_costs_a_step_and_is_told_to_the_model(monkeypatch):
    script = Script([{"action": "login"}, {"action": "click", "target": "Bind everything"}])
    monkeypatch.setattr(llm, "chat", script)
    driver = client_driver()
    result = submit_to_carrier("bramblecote", ANSWERS, driver)
    assert result.status == "quoted"
    log = fallback.history(driver)
    assert log[1]["ok"] is False and "no button or link" in log[1]["refused"]
    assert any("Bind everything" in r for r in script.seen[2][1]["refused"])


def test_the_fallback_stops_after_its_step_bound(monkeypatch):
    monkeypatch.setattr(llm, "chat", Script([{"action": "login"}] + [{"action": "check", "target": "nope"}] * 30))
    driver = client_driver()
    result = submit_to_carrier("bramblecote", ANSWERS, driver)
    assert result.status == "error" and f"after {fallback.MAX_STEPS} steps" in result.reason
    assert len(fallback.history(driver)) == fallback.MAX_STEPS


def test_give_up_needs_a_broker(monkeypatch):
    monkeypatch.setattr(llm, "chat", Script([{"action": "give_up"}]))
    result = submit_to_carrier("bramblecote", ANSWERS, client_driver())
    assert result.status == "error" and "a broker needs to finish" in result.reason


def test_a_missing_fact_means_needs_info_and_nothing_is_submitted(monkeypatch):
    monkeypatch.setattr(llm, "chat", Script())
    answers = {k: v for k, v in ANSWERS.items() if k != "prior_claims_3yr"}
    result = submit_to_carrier("bramblecote", answers, client_driver())
    assert result.status == "needs_info" and result.missing_fields == ["prior_claims_3yr"]
    with Session(db.get_engine()) as s:
        assert s.exec(select(db.PortalSubmission)).all() == []


def test_a_business_the_form_has_no_class_for_is_not_offered(monkeypatch):
    monkeypatch.setattr(llm, "chat", Script())
    result = submit_to_carrier("bramblecote", {**ANSWERS, "industry_category": "roofing"}, client_driver())
    assert result.status == "not_offered"


def test_the_private_rules_decline_heavy_liquor_and_the_agent_reads_it(monkeypatch):
    monkeypatch.setattr(llm, "chat", Script())
    result = submit_to_carrier("bramblecote", {**ANSWERS, "alcohol_sales_pct": 60}, client_driver())
    assert result.status == "declined" and "Liquor" in result.reason


@pytest.mark.parametrize("path", ["/bramblecote/ind/new", "/bramblecote/ind/abc/risk"])
def test_the_portal_wants_a_signed_in_producer(path):
    r = TestClient(main.app).get(path, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/bramblecote/gateway")


def test_the_portal_never_binds_online():
    client = TestClient(main.app)
    assert client.get("/bramblecote/ind/abc/bind").status_code == 403


def test_the_unseen_eval_runs_offline(monkeypatch):
    monkeypatch.setattr(llm, "chat", unseen_eval.reference_llm)
    report = unseen_eval.run(2, "http", offline=True)
    s = report["summary"]
    assert s["packets"] == 2 and s["misses"] == 0 and s["invented_values"] == 0
    assert report["config"]["appetite"]["skipped_but_quoted"] == 0


def test_page_state_is_what_the_fallback_reads():
    page = PageState(url="/x", status=200, html=RESULT)
    assert page_kind(page) == "unknown" and "Indicated annual cost" in view(page.html).cells


def test_the_committed_unseen_report_is_honest_about_values_and_cost():
    from app import eval_reports
    report = eval_reports.unseen_report()
    s = report["summary"]
    assert not report["config"]["offline"] and s["invented_values"] == 0
    assert s["values_as_approved"] == s["values_sent"] and s["cost_usd"] <= unseen_eval.BUDGET_USD
    assert eval_reports.headline()["unseen"]["summary"] == s
