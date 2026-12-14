"""
E7, the carrier follow-up eval: when a carrier answers "needs info", does the loop do what a
careful broker would? Every step goes through the app's own API, as a broker and an owner
would use it, and every check is code.

For each approved application of the latest full document eval:
  1. the submission is created as that application, the owner's unknown facts are marked
     unknown and the broker sets what the approval gate requires (as on the review page),
     then the broker approves and sends it to all 5 carriers, in a real browser with the
     portals' problems switched on (as in E5);
  2. every carrier that answers "needs info" is one case. For each case:
     - the question: names exactly the fields the carrier is missing, and goes to the
       owner for facts about the business, to the broker for anything else
       (ROUTE below, written out by hand, not taken from the agent's code);
     - bad answers are refused and change nothing: an empty box, a value that isn't
       one ("not sure"), the owner answering the broker's question, and the broker
       editing a field the carrier didn't ask about;
     - the true fact (from the packet) is given by whoever was asked, as they'd type it;
       it must be stored with a source pointing at that answer, and audited;
     - the broker resubmits: only that carrier may be tried again (every other
       carrier's result stays as it was), the values it receives are checked against
       the truth, and its decision against the carrier's own rules (evals.quotes).

  .venv/bin/python -m evals.followup_eval                 # Chromium, real model for field mapping
  .venv/bin/python -m evals.followup_eval --offline       # reference mapping, no model, free
  .venv/bin/python -m evals.followup_eval --driver http   # plain HTTP instead of the browser

Writes evals/reports/followups-<n>.json.
"""

import argparse
import json
import secrets
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import config, db, llm
from app.agent.intake import IntakeState, find_question
from app.agent.questions import BROKER_REQUIRED
from app.agent.workflow import Source, SubmissionState, owner_gaps
from app.carriers import CARRIERS, UNSEEN
from app.db import BrokerSubmission, Event, get_engine
from evals import quotes
from evals.packets import build_packets
from evals.reference_mappings import REFERENCE_MAPPINGS
from evals.run import git_commit

REPORTS_DIR = Path(__file__).parent / "reports"
PORTALS = [c for c in CARRIERS if c not in UNSEEN]
MAX_ROUNDS = 3        # questions one carrier may ask before the eval stops answering

# Who should answer a carrier's question about each field: facts about how the business
# runs go to the owner; the policy, the paperwork and the loss-run arithmetic to the broker.
# Written out field by field for this eval, so a routing bug in app/agent/followups.py shows.
OWNER_KNOWS = {"description", "industry_category", "state", "num_employees", "annual_revenue_usd",
               "num_vehicles", "prior_claims_3yr", "years_in_business", "business_name",
               "roof_max_height_ft", "roofing_work_type", "uses_torch_down", "uses_subcontractors",
               "subcontracted_pct", "licensed_capacity", "state_licensed", "transports_children", "has_pool",
               "seating_capacity", "serves_alcohol", "alcohol_sales_pct", "has_deep_fryers", "offers_delivery"}


def expected_route(fields: list[str]) -> str:
    return "owner" if fields and all(f in OWNER_KNOWS for f in fields) else "broker"


def typed(value) -> str:
    """The true fact as a person types it into the answer box: money with $ and commas."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int) and value >= 10_000:
        return f"${value:,}"
    return str(value)


def has_format(field: str) -> bool:
    """A number, date, yes/no or choice: something "not sure" can't pass for."""
    q = find_question(field)
    return q is not None and q.type != "text"


def offline_llm(messages, tools=None, tool_choice=None, model_role="agent", session_id=None, purpose=""):
    from evals.check import reference_llm
    return reference_llm(messages, tools, tool_choice, model_role, session_id, purpose)


# ---------------------------------------------------------------------------
# One business
# ---------------------------------------------------------------------------
def make_submission(client: TestClient, app: dict, packet) -> tuple[str, str]:
    """The application as the document eval left it, in this client's workspace. Returns (id, owner token)."""
    from app.routes.broker import save
    workspace = client.cookies.get("qr_ws")
    state = SubmissionState(owner_chat=IntakeState())
    for field, value in app["answers"].items():
        state.answers[field] = value
        state.sources[field] = [Source(kind="document", document_name="packet", note="document eval application")]
    sid, token = secrets.token_hex(6), secrets.token_urlsafe(16)
    with Session(get_engine()) as s:
        row = BrokerSubmission(id=sid, workspace_id=workspace, sample=None, owner_token=token)
        save(s, row, state)
        s.commit()
    return sid, token


def prepare_and_approve(client: TestClient, sid: str, packet) -> Optional[str]:
    """What the review page makes the broker do: unknown owner facts marked unknown, the start
    date and coverage set from the request, then approve and send to all 5 carriers."""
    with Session(get_engine()) as s:
        state = SubmissionState.model_validate_json(s.get(BrokerSubmission, sid).state_json)
    for field in owner_gaps(state):
        client.post(f"/api/submissions/{sid}/fields/{field}", json={"unknown": True})
    for field in BROKER_REQUIRED:
        if field not in state.answers and field in packet.truth:
            client.post(f"/api/submissions/{sid}/fields/{field}", json={"value": typed(packet.truth[field])})
    res = client.post(f"/api/submissions/{sid}/approve")
    if res.status_code != 200:
        return f"approve: {res.json().get('error')}"
    res = client.post(f"/api/submissions/{sid}/carriers",
                      json={"carriers": PORTALS, "retry_deductible_max": quotes.BROKER_RETRY_MAX})
    if res.status_code != 200:
        return f"carriers: {res.json().get('error')}"
    res = client.post(f"/api/submissions/{sid}/submit")
    return None if res.status_code == 200 else f"submit: {res.json().get('error')}"


def state_of(sid: str) -> tuple[SubmissionState, str]:
    with Session(get_engine()) as s:
        row = s.get(BrokerSubmission, sid)
        return SubmissionState.model_validate_json(row.state_json), row.status


def events(sid: str) -> list[Event]:
    with Session(get_engine()) as s:
        return list(s.exec(select(Event).where(Event.submission_id == sid).order_by(Event.id)))


def run_case(client: TestClient, sid: str, token: str, slug: str, packet, known: dict, round_: int = 1) -> dict:
    """One carrier's "needs info": question, refusals, answer, resubmit. Every check is code."""
    state, _ = state_of(sid)
    first = next(q for q in state.quotes if q["carrier"] == slug)
    fu = next((f for f in reversed(state.followups) if f["carrier"] == slug), None)
    row = {"packet_id": packet.id, "industry": packet.category, "carrier": slug, "round": round_,
           "missing_fields": first["missing_fields"], "checks": {}, "notes": []}
    checks = row["checks"]
    if fu is None:
        checks["question_opened"] = False
        return row
    fields = fu["fields"]
    route = expected_route(fields)
    row.update(question=fu["question"], asked=fu["asked"], expected_asked=route)
    checks["question_opened"] = True
    checks["names_the_missing_fields"] = sorted(fields) == sorted(first["missing_fields"]) and bool(fields)
    checks["routed_right"] = fu["asked"] == route
    checks["question_audited"] = any(e.actor == f"carrier:{slug}" and e.action == "asked" for e in events(sid))

    truth = {f: packet.truth[f] for f in fields if f in packet.truth}
    if set(truth) != set(fields):
        row["outcome"] = "unanswerable"     # nobody knows the fact: the case stops at the question
        row["notes"].append(f"no true value for {sorted(set(fields) - set(truth))}")
        return row

    url = (f"/api/owner/{token}/followups/{slug}" if fu["asked"] == "owner"
           else f"/api/submissions/{sid}/followups/{slug}")
    before, _ = state_of(sid)
    # Already answered for another carrier of the same submission: the person is asked twice.
    row["already_answered"] = [f for f in fields if f in before.answers]
    refused = {"empty": client.post(url, json={"values": {f: "" for f in fields}}).status_code == 422}
    if any(has_format(f) for f in fields):   # free text (an address) has no format to check against
        refused["not_a_value"] = client.post(
            url, json={"values": {f: "not sure" if has_format(f) else typed(truth[f]) for f in fields}}
        ).status_code == 422
    if fu["asked"] == "broker":
        refused["owner_on_broker_question"] = client.post(
            f"/api/owner/{token}/followups/{slug}", json={"values": {f: typed(v) for f, v in truth.items()}}
        ).status_code == 403
    other = next(f for f in ("years_in_business", "num_employees", "business_name") if f not in fields)
    refused["edit_unasked_field"] = client.post(f"/api/submissions/{sid}/fields/{other}",
                                                json={"value": "7"}).status_code == 409
    after, _ = state_of(sid)
    checks["bad_answers_refused"] = all(refused.values())
    checks["refusals_changed_nothing"] = after.answers == before.answers and \
        next(f for f in reversed(after.followups) if f["carrier"] == slug)["resolved"] is False
    row["refused"] = refused

    res = client.post(url, json={"values": {f: typed(v) for f, v in truth.items()}})
    state, _ = state_of(sid)
    checks["answer_accepted"] = res.status_code == 200
    checks["answer_is_the_truth"] = all(state.answers.get(f) == v for f, v in truth.items())
    # The source for THIS answer (the same fact answered for another carrier earlier stays as a source too).
    sources = [next((x for x in reversed(state.sources.get(f, [])) if fu["question"] in (x.note or "")), None)
               for f in fields]
    if fu["asked"] == "owner":
        chat = state.owner_chat.messages if state.owner_chat else []
        checks["answer_cited"] = all(
            s is not None and s.kind == "owner" and s.message is not None
            and [m for m in chat if m["role"] == "user"][s.message - 1]["content"] == s.quote
            and all(typed(truth[f]) in s.quote for f in fields) for s in sources)
    else:
        checks["answer_cited"] = all(s is not None and s.kind == "broker" for s in sources)
    log = events(sid)
    checks["answer_audited"] = all(any(e.action == "answered carrier question" and e.field == f
                                       and e.actor == fu["asked"] for e in log) for f in fields)

    others = {q["carrier"]: (q["status"], q["reference"], q.get("seconds")) for q in state.quotes
              if q["carrier"] != slug}
    res = client.post(f"/api/submissions/{sid}/carriers/{slug}/resubmit")
    state, status = state_of(sid)
    checks["resubmitted"] = res.status_code == 200
    checks["only_that_carrier"] = others == {q["carrier"]: (q["status"], q["reference"], q.get("seconds"))
                                             for q in state.quotes if q["carrier"] != slug}
    final = next((q for q in state.quotes if q["carrier"] == slug), None)
    facts = {**known, **truth}
    want, _ = quotes.expected_outcome(slug, facts)
    row.update(outcome=final["status"] if final else "none", expected_outcome=want,
               premium=final.get("premium") if final else None, reason=final.get("reason", "") if final else "")
    checks["outcome_as_the_rules"] = bool(final) and final["status"] == want
    got = quotes.received(final["reference"]) if final and final.get("reference") else {}
    row["fields"] = quotes.score_fields(slug, facts, got) if got else {}
    answered_names = {name for name, spec in REFERENCE_MAPPINGS[slug].items() if spec[0] in fields}
    row["answered_at_carrier"] = {n: v for n, v in row["fields"].items() if n in answered_names}
    if final and final["status"] in ("quoted", "declined"):
        checks["answered_fact_reached_the_carrier"] = bool(row["answered_at_carrier"]) and \
            all(v == "correct" for v in row["answered_at_carrier"].values())
    checks["resubmit_audited"] = any(e.action == "resubmitted" and CARRIERS[slug].name in (e.detail or "")
                                     for e in events(sid))
    return row


def run_business(client: TestClient, app: dict, packet) -> tuple[list[dict], Optional[str], dict]:
    sid, token = make_submission(client, app, packet)
    failed = prepare_and_approve(client, sid, packet)
    if failed:
        return [], failed, {}
    state, _ = state_of(sid)
    first = {q["carrier"]: q["status"] for q in state.quotes}
    known = {k: packet.truth[k] for k in state.answers if k in packet.truth}
    rows = []
    for slug in PORTALS:
        if first.get(slug) != "needs_info":
            continue
        for round_ in range(1, MAX_ROUNDS + 1):   # a carrier may ask again, about a later page
            row = run_case(client, sid, token, slug, packet, known, round_)
            rows.append(row)
            if row.get("outcome") != "needs_info":
                break
            known = {**known, **{f: packet.truth[f] for f in row["missing_fields"] if f in packet.truth}}
    return rows, None, first


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------
CHECKS = ["question_opened", "names_the_missing_fields", "routed_right", "question_audited",
          "bad_answers_refused", "refusals_changed_nothing", "answer_accepted", "answer_is_the_truth",
          "answer_cited", "answer_audited", "resubmitted", "only_that_carrier", "outcome_as_the_rules",
          "answered_fact_reached_the_carrier", "resubmit_audited"]


def summarize(rows: list[dict], businesses: int, firsts: list[dict]) -> dict:
    per_check = {c: {"passed": sum(r["checks"].get(c) is True for r in rows),
                     "of": sum(c in r["checks"] for r in rows)} for c in CHECKS}
    answered = [r for r in rows if r.get("outcome") not in (None, "unanswerable")]
    verdicts = [v for r in answered for v in r.get("fields", {}).values()]
    failed = [f"#{r['packet_id']} {r['carrier']}: {c}" for r in rows for c, ok in r["checks"].items() if not ok]
    return {
        "businesses": businesses,
        "businesses_with_a_question": len({r["packet_id"] for r in rows}),
        "cases": len(rows),
        "to_owner": sum(r.get("asked") == "owner" for r in rows),
        "to_broker": sum(r.get("asked") == "broker" for r in rows),
        "unanswerable": sum(r.get("outcome") == "unanswerable" for r in rows),
        "asked_again_for_a_fact_already_answered": sum(bool(r.get("already_answered")) for r in rows),
        "resubmitted": len(answered),
        "outcomes": {s: sum(r.get("outcome") == s for r in answered)
                     for s in ("quoted", "declined", "needs_info", "not_offered", "error")},
        "cases_all_checks_passed": sum(all(r["checks"].values()) for r in rows),
        "checks_passed": sum(p["passed"] for p in per_check.values()),
        "checks_run": sum(p["of"] for p in per_check.values()),
        "per_check": per_check,
        "values_checked_after_resubmit": len(verdicts),
        "values_correct_after_resubmit": round(sum(v == "correct" for v in verdicts) / max(1, len(verdicts)), 4),
        "invented_after_resubmit": sum(v == "invented" for v in verdicts),
        "businesses_quoted_only_after_a_followup": len(
            {r["packet_id"] for r in answered if r["outcome"] == "quoted"}
            - {f["packet_id"] for f in firsts if "quoted" in f["statuses"].values()}),
        "failed": failed,
    }


def run(driver: str = "browser", offline: bool = False, limit: Optional[int] = None, save: bool = True) -> dict:
    docs = quotes.latest_docs_report()
    if docs is None:
        raise SystemExit("No full document eval yet: run python -m evals.docs_eval first.")
    applications = quotes.applications_from_report(docs)[:limit]
    packets = {p.id: p for p in build_packets()}
    session_id = f"eval-followups-{int(time.time())}"   # "eval": the eval spend cap
    from app.main import app as web_app
    from app.routes import broker
    with tempfile.TemporaryDirectory() as tmp:
        saved = (config.SUBMIT_IN_BACKGROUND, broker.make_driver, broker.llm_session, llm.chat,
                 config.RATE_LIMIT_PER_MINUTE, config.DB_PATH)
        config.DB_PATH, db._engine = Path(tmp) / "followups.db", None   # a throwaway database
        config.SUBMIT_IN_BACKGROUND = False                            # each run finishes before the reply
        config.RATE_LIMIT_PER_MINUTE = 10_000                          # one visitor sending hundreds a minute
        broker.llm_session = lambda submission_id: session_id          # one spend counter for the whole eval
        if offline:
            llm.chat = offline_llm
        rows, failures, firsts = [], [], []
        started = time.perf_counter()
        try:
            with quotes.drivers(driver) as make_driver:
                broker.make_driver = make_driver
                client = TestClient(web_app)
                client.get("/healthz")
                for i, app in enumerate(applications):
                    packet = packets[app["packet_id"]]
                    got, failed, first = run_business(client, app, packet)
                    firsts.append({"packet_id": packet.id, "statuses": first})
                    if failed:
                        failures.append({"packet_id": packet.id, "error": failed})
                    rows += got
                    print(f"[{i + 1:>2}/{len(applications)}] #{packet.id:<3}{packet.category:<11}"
                          + ("  " + failed if failed else "  ".join(
                              f"{r['carrier']}: {r.get('asked', '?')} -> {r.get('outcome', '?')}"
                              + ("" if all(r["checks"].values()) else " (MISS)") for r in got)), flush=True)
        finally:
            cost = llm.session_cost(session_id) if not offline else 0.0
            (config.SUBMIT_IN_BACKGROUND, broker.make_driver, broker.llm_session, llm.chat,
             config.RATE_LIMIT_PER_MINUTE, config.DB_PATH) = saved
            db._engine = None
    summary = summarize(rows, len(applications), firsts)
    summary.update(setup_failures=len(failures), cost_usd=round(cost, 5),
                   minutes=round((time.perf_counter() - started) / 60, 1))
    report = {"created_at": db.utc_now().isoformat(timespec="seconds"),
              "config": {"agent_model": None if offline else config.MODELS["agent"], "offline": offline,
                         "driver": driver, "hazards": config.PORTAL_HAZARDS, "docs_run": docs["run"],
                         "git_commit": git_commit(), "broker_retry_max": quotes.BROKER_RETRY_MAX,
                         "notes": [
                             "Cases are the carriers that answered 'needs info' to an approved application; "
                             "the true facts come from the packets, as the owner or broker would look them up.",
                             "The model only maps portal fields here (as in E5); the follow-up loop itself is "
                             "code, so the checks measure that code end to end through the app's API.",
                             "Known weakness, counted in asked_again_for_a_fact_already_answered: when several "
                             "carriers ask for the same fact, each question goes to the owner or broker, even "
                             "after the first answer.",
                             "'not sure' is only tried on fields with a format (numbers, dates, yes/no, choices); "
                             "a free-text answer such as an address has nothing to check it against.",
                             "The expected routing (OWNER_KNOWS in evals/followup_eval.py) was written by the same "
                             "author as app/agent/followups.py.",
                         ]},
              "summary": summary, "setup_failures": failures, "rows": rows}
    if save:
        REPORTS_DIR.mkdir(exist_ok=True)
        n = 1 + max([int(p.stem.split("-")[1]) for p in REPORTS_DIR.glob("followups-*.json")
                     if p.stem.split("-")[1].isdigit()] or [0])
        path = REPORTS_DIR / f"followups-{n}.json"
        path.write_text(json.dumps(report, indent=2) + "\n")
        report["path"] = str(path)
    return report


def print_report(report: dict) -> None:
    s = report["summary"]
    print(f"\n{s['cases']} carrier questions from {s['businesses_with_a_question']} of {s['businesses']} businesses "
          f"({s['to_owner']} to the owner, {s['to_broker']} to the broker, {s['unanswerable']} unanswerable)")
    print(f"  Checks passed        {s['checks_passed']}/{s['checks_run']} · cases with every check passed "
          f"{s['cases_all_checks_passed']}/{s['cases']}")
    for c, p in s["per_check"].items():
        print(f"    {c:<36}{p['passed']}/{p['of']}")
    print(f"  After resubmitting   {s['outcomes']} · values {s['values_correct_after_resubmit']:.1%} of "
          f"{s['values_checked_after_resubmit']} correct, {s['invented_after_resubmit']} invented")
    print(f"  Asked again for a fact already answered for another carrier: "
          f"{s['asked_again_for_a_fact_already_answered']}")
    print(f"  Quoted only after a follow-up: {s['businesses_quoted_only_after_a_followup']} businesses")
    print(f"  Setup failures {s['setup_failures']} · ${s['cost_usd']:.4f} · {s['minutes']} min")
    for line in s["failed"][:20]:
        print(f"  MISS {line}")
    if "path" in report:
        print(f"\n  {report['path']}")


def main(argv=None) -> dict:
    parser = argparse.ArgumentParser(description="E7: the carrier follow-up loop, end to end.")
    parser.add_argument("--driver", choices=["browser", "http"], default="browser")
    parser.add_argument("--offline", action="store_true", help="reference field mapping instead of the model")
    parser.add_argument("--limit", type=int, help="only the first N applications")
    parser.add_argument("--no-save", action="store_true")
    args = parser.parse_args(argv)
    report = run(args.driver, args.offline, args.limit, save=not args.no_save)
    print_report(report)
    return report


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
