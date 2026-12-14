"""
E5, the submission eval: every approved application from the latest document
eval (E1 + E2) goes through all 5 carrier portals, in a real browser with the
portals' problems switched on (an expiring login, a flaky page, a slow page),
and every value each portal RECEIVED is checked against the packet's ground truth.

  .venv/bin/python -m evals.quotes                 # Chromium against a local server
  .venv/bin/python -m evals.quotes --driver http   # the same loop over plain HTTP

Ground truth for each portal field is the hand-written reference mapping
(evals/reference_mappings.py) applied to the packet's true facts, written out
independently of the agent's own transforms. So this catches mistakes anywhere
in the pipeline: a fact extracted wrong, a field mapped wrong, a unit or date
format converted wrong.

When a carrier needs a fact the owner didn't know, the owner "looks it up": the
eval supplies just that fact from the packet's truth, and the agent resubmits to
that carrier, as a broker would after one follow-up question. The broker allows
carriers to raise the deductible to $2,500 (BROKER_RETRY_MAX).

Each portal field that arrived is one of:
  correct   - what the carrier should have received
  wrong     - a different value
  invented  - a value the documents and owner never stated
  missing   - nothing, though the fact was known
"""

import argparse
import contextlib
import json
import socket
import threading
import time
from datetime import date
from pathlib import Path
from typing import Callable, Optional

from sqlmodel import Session, delete, select

from app import config, llm
from app.agent import appetite, submit_browser
from app.carriers import CARRIERS, UNSEEN, validate_form  # UNSEEN: measured by evals/unseen_eval.py
from app.db import PortalMapping, PortalSubmission, get_engine, utc_now
from evals.packets import build_packets
from evals.reference_mappings import DATE_FORMATS, REFERENCE_MAPPINGS
from evals.run import git_commit

REPORTS_DIR = Path(__file__).parent / "reports"
TEXT_SOURCES = {"description"}     # free text: checked for presence, not exact words
BROKER_RETRY_MAX = 2500
# Per industry, the facts that only other industries have (written out, not computed by the agent's code).
_INDUSTRY_FIELDS = {"roofing": {"roof_max_height_ft", "roofing_work_type", "uses_torch_down", "uses_subcontractors",
                                "subcontracted_pct"},
                    "daycare": {"licensed_capacity", "state_licensed", "transports_children", "has_pool"},
                    "restaurant": {"seating_capacity", "serves_alcohol", "alcohol_sales_pct", "has_deep_fryers",
                                   "offers_delivery"}}
OTHER_INDUSTRY_FIELDS = {ind: set().union(*(f for other, f in _INDUSTRY_FIELDS.items() if other != ind))
                         for ind in [*_INDUSTRY_FIELDS, "other"]}


# ---------------------------------------------------------------------------
# Ground truth, written independently of the agent's code
# ---------------------------------------------------------------------------
def expected_text(slug: str, name: str, transform: str, value, option_map: dict) -> Optional[str]:
    """The carrier's expected value as the portal stores it. Ground truth that reused the
    agent's own transform code would share its bugs and never catch them."""
    if transform == "thousands":
        return str(round(value / 1000))
    if transform == "yes_no" or isinstance(value, bool):
        return "yes" if value else "no"
    if transform == "choice":
        return option_map.get(str(value))
    if transform == "date":
        return date.fromisoformat(value).strftime(DATE_FORMATS.get(f"{slug}.{name}", "%m/%d/%Y"))
    return str(value)


def expected_payload(slug: str, facts: dict) -> dict[str, str]:
    """What this carrier should receive, given the known facts (fields it hides are left out)."""
    payload = {}
    for f in CARRIERS[slug].fields:
        spec = REFERENCE_MAPPINGS[slug].get(f.name)
        if spec is None or spec[0] not in facts:
            continue
        if f.show_if and payload.get(f.show_if[0]) not in f.show_if[1]:
            continue
        text = expected_text(slug, f.name, spec[1], facts[spec[0]], spec[2] if len(spec) > 2 else {})
        if f.type in ("select", "yes_no") and text not in f.options:
            continue            # the dropdown has no such option (e.g. a state the carrier doesn't write)
        if text is not None:
            payload[f.name] = text
    return payload


def expected_status(slug: str, facts: dict) -> str:
    return expected_outcome(slug, facts)[0]


def expected_outcome(slug: str, facts: dict) -> tuple[str, dict]:
    """What should happen, and the facts the final submission should carry: the carrier's
    own rules applied to the known facts, with one retry if a decline names a deductible
    the broker allowed."""
    carrier, payload = CARRIERS[slug], expected_payload(slug, facts)
    gaps = []
    for f in carrier.fields:
        if not f.required or f.name in payload or f.type == "checkbox":
            continue
        if f.show_if and payload.get(f.show_if[0]) not in f.show_if[1]:
            continue
        spec = REFERENCE_MAPPINGS[slug].get(f.name)
        if spec and spec[0] in facts and (spec[1] == "choice" or f.type in ("select", "yes_no")):
            gaps.append("not_offered")
        elif spec and spec[0] in OTHER_INDUSTRY_FIELDS.get(facts.get("industry_category"), ()):
            gaps.append("not_offered")          # e.g. a roofing specialist's "Trade" for a restaurant
        else:
            gaps.append("needs_info")
    if gaps:   # a carrier that can't write the business isn't worth a question to the owner
        return ("not_offered" if "not_offered" in gaps else "needs_info"), facts
    data, errors = validate_form(carrier, payload)
    if errors:
        return "invalid", facts
    decision = carrier.decide(data)
    condition, current = decision.condition, facts.get("deductible") or 0
    if decision.status == "declined" and condition and current < condition["min"] <= BROKER_RETRY_MAX:
        retried = {**facts, "deductible": condition["min"]}
        return expected_outcome(slug, retried)[0], retried
    return decision.status, facts


def received(reference: str) -> dict:
    with Session(get_engine()) as db:
        row = db.exec(select(PortalSubmission).where(PortalSubmission.reference == reference)).first()
    return json.loads(row.received_json) if row else {}


def score_fields(slug: str, facts: dict, got: dict) -> dict[str, str]:
    want, results = expected_payload(slug, facts), {}
    for f in CARRIERS[slug].fields:
        spec = REFERENCE_MAPPINGS[slug].get(f.name)
        g = None if got.get(f.name) is None else str(got[f.name])
        w = want.get(f.name)
        if g is None and w is None:
            continue
        if g is None:
            results[f.name] = "missing"
        elif w is None:
            results[f.name] = "invented"
        elif spec and spec[0] in TEXT_SOURCES:
            results[f.name] = "correct"            # description present on both sides
        elif spec and spec[0] == "business_name":
            same = "".join(ch for ch in g.lower() if ch.isalnum()) == "".join(ch for ch in w.lower() if ch.isalnum())
            results[f.name] = "correct" if same else "wrong"
        else:
            results[f.name] = "correct" if g == w else "wrong"
    return results


def mapping_accuracy() -> dict[str, float]:
    """How much of the LLM's cached mapping (one row per portal page) matches the reference."""
    learned = {slug: {} for slug in CARRIERS}
    with Session(get_engine()) as db:
        for row in db.exec(select(PortalMapping)):
            learned.setdefault(row.carrier, {}).update(json.loads(row.mapping_json))
    out = {}
    for slug, reference in ((s, r) for s, r in REFERENCE_MAPPINGS.items() if s not in UNSEEN):
        right = 0
        for name in (f.name for f in CARRIERS[slug].fields):
            spec, m = reference.get(name), learned[slug].get(name)
            want = (spec[0], spec[1], spec[2] if len(spec) > 2 else {}) if spec else (None,)
            have = (m["source"], m["transform"], m["option_map"]) if m and m["source"] else (None,)
            right += want == have
        out[slug] = round(right / len(CARRIERS[slug].fields), 3)
    return out


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------
def applications_from_report(report: dict) -> list[dict]:
    """The approved applications of a document eval run: what the broker would submit."""
    return [{"packet_id": r["packet_id"], "answers": r["answers"]} for r in report["packets"]
            if r.get("answers") and not r.get("error")]


def applications_from_truth(packet_ids: list[int]) -> list[dict]:
    """Perfect applications (the facts the documents and owner state), for offline checks."""
    packets = {p.id: p for p in build_packets()}
    return [{"packet_id": i, "answers": known_facts(packets[i])} for i in packet_ids]


def known_facts(packet) -> dict:
    """What the documents state plus what the owner knows: everything but the facts that
    are in neither (those come from a follow-up, if a carrier asks)."""
    return {k: v for k, v in packet.truth.items() if k not in packet.owner_unknown or k in packet.in_documents}


def score_row(packet_id: int, category: str, decision: str, r, facts: dict, stage: str,
              approved: Optional[dict] = None) -> dict:
    """facts: the truth for what the application carries. approved: the application itself.
    Scored twice: against the truth (did the right value reach the carrier?) and against the
    approved application (did the agent pass on exactly what the broker approved?)."""
    approved = facts if approved is None else approved
    got = received(r.reference) if r.reference else {}
    status, facts = expected_outcome(r.carrier, facts)
    status_approved, approved = expected_outcome(r.carrier, approved)
    return {"packet_id": packet_id, "industry": category, "carrier": r.carrier, "stage": stage,
            "appetite": decision, "status": r.status, "expected_status": status,
            "expected_status_as_approved": status_approved,
            "premium": r.premium, "reason": r.reason, "missing": r.missing_fields, "retried": bool(r.retried),
            "recovered": r.recovered, "seconds": r.seconds,
            "fields": score_fields(r.carrier, facts, got) if r.reference else {},
            "fields_as_approved": score_fields(r.carrier, approved, got) if r.reference else {}}


def replay(applications: list[dict], make_driver: Callable, session_id: str,
           verbose: bool = True) -> tuple[list[dict], list[float]]:
    """Send every application to all carriers, with one follow-up for facts the owner
    didn't know. Returns the scored rows and the seconds per business."""
    rows, timings = [], []
    packets = {p.id: p for p in build_packets()}
    for i, app in enumerate(applications):
        packet = packets[app["packet_id"]]
        # The truth for every fact the approved application carries. A wrong value on the
        # application still scores as wrong at the carrier; a fact the application lacks is
        # the gap-fill's miss (E2), and here it should come back as "needs info".
        known = {k: packet.truth[k] for k in app["answers"] if k in packet.truth}
        decisions = {m.carrier: m.decision for m in appetite.match(app["answers"])}
        start = time.perf_counter()
        results = submit_browser.submit_all([c for c in CARRIERS if c not in UNSEEN], app["answers"], make_driver,
                                            retry_deductible_max=BROKER_RETRY_MAX, session_id=session_id)
        timings.append(time.perf_counter() - start)
        line = []
        for r in results:
            rows.append(score_row(packet.id, packet.category, decisions[r.carrier], r, known, "first",
                                  app["answers"]))
            final = r
            if r.status == "needs_info":   # the owner looks up just what was asked for
                looked_up = {f: packet.truth[f] for f in r.missing_fields if f in packet.truth}
                if looked_up:
                    driver = make_driver()
                    try:
                        final = submit_browser.submit_to_carrier(r.carrier, {**app["answers"], **looked_up}, driver,
                                                                 BROKER_RETRY_MAX, session_id)
                    finally:
                        driver.close()
                    rows.append(score_row(packet.id, packet.category, decisions[r.carrier], final,
                                          {**known, **looked_up}, "after_followup",
                                          {**app["answers"], **looked_up}))
            line.append(f"{r.carrier}={r.status}" + (f"->{final.status}" if final is not r else ""))
        if verbose:
            print(f"[{i + 1:>2}/{len(applications)}] #{packet.id:<3}{packet.category:<11}" + "  ".join(line),
                  flush=True)
    return rows, timings


def summarize(rows: list[dict], businesses: int) -> dict:
    """The headline numbers for a set of scored rows."""
    arrived = [r for r in rows if r["fields"]]
    verdicts = [v for r in arrived for v in r["fields"].values()]
    approved_verdicts = [v for r in arrived for v in r.get("fields_as_approved", r["fields"]).values()]
    first = [r for r in rows if r["stage"] == "first"]
    # The final answer per business and carrier: after the follow-up, if there was one.
    final = list({(r["packet_id"], r["carrier"]): r for r in rows}.values())
    statuses = ("quoted", "declined", "needs_info", "not_offered", "error")
    by_carrier = {slug: {s: sum(r["status"] == s for r in final if r["carrier"] == slug) for s in statuses}
                  for slug in CARRIERS if slug not in UNSEEN}
    sent = [r for r in final if r["appetite"] == "send"]
    submitted = [r for r in final if r["status"] in ("quoted", "declined")]

    def with_a_quote(rs):
        return len({r["packet_id"] for r in rs if r["status"] == "quoted"})

    return {
        "businesses": businesses,
        "submissions": len(rows),
        "followups": sum(r["stage"] == "after_followup" for r in rows),
        "arrived": len(arrived),
        "values_checked": len(verdicts),
        "values_correct": round(sum(v == "correct" for v in verdicts) / max(1, len(verdicts)), 4),
        "invented_at_carrier": sum(v == "invented" for v in verdicts),
        "wrong_at_carrier": sum(v == "wrong" for v in verdicts),
        "missing_at_carrier": sum(v == "missing" for v in verdicts),
        "decisions_match": round(sum(r["status"] == r["expected_status"] for r in rows) / max(1, len(rows)), 4),
        # The submission agent alone: the approved application passed on exactly, and the
        # carriers' decisions on it. Differences from the truth above are the application's.
        "values_as_approved": round(sum(v == "correct" for v in approved_verdicts) / max(1, len(approved_verdicts)), 4),
        "decisions_as_approved": round(sum(r["status"] == r.get("expected_status_as_approved", r["expected_status"])
                                           for r in rows) / max(1, len(rows)), 4),
        "errors": sum(r["status"] == "error" for r in rows),
        "recovered": sum(len(r["recovered"]) for r in rows),
        "retries": sum(r["retried"] for r in rows),
        "businesses_with_a_quote_first": with_a_quote(first),
        "businesses_with_a_quote": with_a_quote(final),
        "quotes": sum(r["status"] == "quoted" for r in final),
        "skipped_but_quoted": sum(r["appetite"] == "skip" and r["status"] == "quoted" for r in final),
        "hit_ratio_appetite": round(sum(r["status"] == "quoted" for r in sent) / max(1, len(sent)), 3),
        "hit_ratio_send_all": round(sum(r["status"] == "quoted" for r in submitted) / max(1, len(submitted)), 3),
        "by_carrier": by_carrier,
    }


# ---------------------------------------------------------------------------
# Drivers: a browser against a local server, or plain HTTP in-process
# ---------------------------------------------------------------------------
def http_driver_factory() -> Callable:
    from fastapi.testclient import TestClient

    from app.main import app
    return lambda: submit_browser.HttpDriver(TestClient(app))


@contextlib.contextmanager
def local_server():
    """This app on a free local port, in a thread: the portals the browser drives."""
    import uvicorn

    from app.main import app
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@contextlib.contextmanager
def drivers(kind: str):
    if kind == "http":
        yield http_driver_factory()
        return
    with local_server() as base:
        yield lambda: submit_browser.PlaywrightDriver(base)


# ---------------------------------------------------------------------------
# The full eval
# ---------------------------------------------------------------------------
def latest_docs_report() -> Optional[dict]:
    paths = sorted(REPORTS_DIR.glob("docs-*.json"), key=lambda p: int(p.stem.split("-")[1]))
    full = [json.loads(p.read_text()) for p in paths]
    full = [r for r in full if len(r["packets"]) >= 50]
    return full[-1] if full else None


def run(driver: str = "browser", fresh_mapping: bool = True, save: bool = True) -> dict:
    docs = latest_docs_report()
    if docs is None:
        raise SystemExit("No full document eval yet: run python -m evals.docs_eval first.")
    session_id = f"quotes-eval-{int(time.time())}"
    if fresh_mapping:
        with Session(get_engine()) as db:
            db.exec(delete(PortalMapping))
            db.commit()
    applications = applications_from_report(docs)
    with drivers(driver) as make_driver:
        rows, timings = replay(applications, make_driver, session_id)
    summary = summarize(rows, len(applications))
    summary.update({
        "first_run_seconds": round(timings[0], 1) if timings else 0,
        "seconds_per_business": round(sum(timings[1:]) / max(1, len(timings) - 1), 2),
        "mapping_cost_usd": round(llm.session_cost(session_id), 5),
        "mapping_accuracy": mapping_accuracy(),
    })
    report = {"created_at": utc_now().isoformat(timespec="seconds"),
              "config": {"agent_model": config.MODELS["agent"], "reasoning_effort": config.REASONING_EFFORT,
                         "git_commit": git_commit(), "docs_run": docs["run"], "driver": driver,
                         "hazards": config.PORTAL_HAZARDS, "broker_retry_max": BROKER_RETRY_MAX},
              "summary": summary, "rows": rows}
    if save:
        REPORTS_DIR.mkdir(exist_ok=True)
        run_id = 1 + max([int(p.stem.split("-")[1]) for p in REPORTS_DIR.glob("quotes-*.json")] or [0])
        report["run_id"] = run_id
        path = REPORTS_DIR / f"quotes-{run_id}.json"
        path.write_text(json.dumps(report, indent=2))
        report["path"] = str(path)
    return report


def print_report(report: dict) -> None:
    s = report["summary"]
    print(f"\nQuotes run {report.get('run_id', '(not saved)')} · {s['businesses']} businesses from docs run "
          f"{report['config']['docs_run']} · {s['submissions']} portal submissions ({report['config']['driver']})")
    print(f"  Values received correctly   {s['values_correct']:.1%} of {s['values_checked']}")
    print(f"  Invented values at carriers {s['invented_at_carrier']}")
    print(f"  Wrong / missing             {s['wrong_at_carrier']} / {s['missing_at_carrier']}")
    print(f"  Decisions match the rules   {s['decisions_match']:.0%}")
    print(f"  Portal problems recovered   {s['recovered']} · retries {s['retries']} · errors {s['errors']}")
    print(f"  Businesses with a quote     {s['businesses_with_a_quote_first']} of {s['businesses']} at first, "
          f"{s['businesses_with_a_quote']} after {s['followups']} follow-ups ({s['quotes']} quotes in all)")
    print(f"  Hit ratio                   {s['hit_ratio_appetite']:.0%} with appetite, "
          f"{s['hit_ratio_send_all']:.0%} sending to all · skipped but quoted {s['skipped_but_quoted']}")
    print(f"  Time                        {s['first_run_seconds']}s first (mapping), "
          f"{s['seconds_per_business']}s per business after")
    print(f"  Mapping                     ${s['mapping_cost_usd']:.4f}, accuracy "
          + ", ".join(f"{k} {v:.0%}" for k, v in s["mapping_accuracy"].items()))
    mismatches = [r for r in report["rows"] if r["status"] != r["expected_status"]
                  or any(v != "correct" for v in r["fields"].values())]
    if mismatches:
        print("\n  Look at these:")
        for r in mismatches[:10]:
            bad = {k: v for k, v in r["fields"].items() if v != "correct"}
            print(f"    #{r['packet_id']} {r['carrier']} [{r['stage']}]: {r['status']} "
                  f"(expected {r['expected_status']}) {bad} {r['reason']}")
    if "path" in report:
        print(f"\n  Full report: {report['path']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Send the document eval's applications to the carrier portals.")
    parser.add_argument("--driver", choices=["browser", "http"], default="browser")
    parser.add_argument("--keep-mapping", action="store_true", help="reuse the cached mapping")
    args = parser.parse_args(argv)
    report = run(driver=args.driver, fresh_mapping=not args.keep_mapping)
    print_report(report)
    return report


if __name__ == "__main__":
    main()
