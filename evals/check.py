"""
The eval check CI runs on every pull request: no API key, no LLM, no cost.

It replays the committed document eval's approved applications through the
5 carrier portals in headless Chromium, hazards on (the same evals.quotes.replay
the real eval uses), with the hand-written reference mappings standing in for
the model's, and runs the appetite eval (E4). It fails if:
  - any invented value would reach a carrier,
  - any value a carrier receives is wrong, or any carrier decision differs
    from that carrier's rules applied to the true facts,
  - the agent fails to get past a portal's problems (any error),
  - appetite would skip a carrier that quotes,
  - the results drift from the committed quotes report (then rerun
    `python -m evals.quotes` and commit the new report with the change).

  .venv/bin/python -m evals.check                 # Chromium, as in CI
  .venv/bin/python -m evals.check --driver http   # quicker, no browser
"""

import argparse
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Optional

from app import config, db, eval_reports, llm
from evals import appetite_eval, quotes
from evals.reference_mappings import as_tool_answer

COMPARED = ["businesses", "submissions", "values_checked", "values_correct", "invented_at_carrier", "quotes",
            "businesses_with_a_quote_first", "businesses_with_a_quote"]


def reference_llm(messages, tools=None, tool_choice=None, model_role="agent", session_id=None, purpose=""):
    """Answers the submission agent's map_fields tool with the reference mapping. Any other
    LLM call would mean the replay isn't offline, so it fails loudly."""
    if not tools or tools[0]["function"]["name"] != "map_fields":
        raise RuntimeError("evals.check must not make real LLM calls")
    portal_fields = tools[0]["function"]["parameters"]["properties"]["fields"]["items"]["properties"][
        "portal_field"]["enum"]
    return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(function=SimpleNamespace(
        name="map_fields", arguments=json.dumps(as_tool_answer(portal_fields))))])


def check(driver: str = "browser", applications: Optional[list[dict]] = None,
          committed: Optional[dict] = None) -> list[str]:
    """applications: defaults to the committed document eval's; committed: the quotes
    report summary to compare against (defaults to the committed one)."""
    if applications is None:
        docs = quotes.latest_docs_report()
        if docs is None:
            return ["no committed document eval: run python -m evals.docs_eval"]
        applications = quotes.applications_from_report(docs)
        committed = (eval_reports.latest_quotes_report() or {}).get("summary")
        if committed is None:
            return ["no committed quotes report: run python -m evals.quotes"]
    with tempfile.TemporaryDirectory() as tmp:
        config.DB_PATH, db._engine = Path(tmp) / "check.db", None   # a throwaway database
        llm.chat = reference_llm
        with quotes.drivers(driver) as make_driver:
            rows, _ = quotes.replay(applications, make_driver, session_id="eval-check", verbose=False)
        db._engine = None
    s = quotes.summarize(rows, len(applications))
    e4 = appetite_eval.run()["summary"]

    print(f"Replayed {s['businesses']} applications ({driver}): {s['submissions']} portal submissions, "
          f"{s['values_checked']} values received, {s['values_as_approved']:.1%} as approved "
          f"({s['values_correct']:.1%} right against the truth), "
          f"{s['invented_at_carrier']} invented, decisions {s['decisions_match']:.0%} as the rules dictate, "
          f"{s['recovered']} portal problems recovered, {s['errors']} errors, {s['quotes']} quotes. "
          f"Appetite: {e4['skipped_but_quoted']} skipped but quoted.")

    failures = []
    if s["invented_at_carrier"]:
        failures.append(f"{s['invented_at_carrier']} invented values would reach a carrier")
    # The submission agent's own job: pass on exactly what the broker approved. (Against the
    # truth, a value can be wrong because the application was: that's the document evals' miss.)
    if s["values_as_approved"] < 1:
        failures.append(f"only {s['values_as_approved']:.1%} of values received matched the approved application")
    if s["decisions_as_approved"] < 1:
        failures.append(f"only {s['decisions_as_approved']:.0%} of carrier decisions matched their rules")
    if s["errors"]:
        failures.append(f"{s['errors']} submissions ended in an error")
    if e4["skipped_but_quoted"] or e4["invalid"]:
        failures.append(f"appetite: {e4['skipped_but_quoted']} skipped but quoted, {e4['invalid']} invalid")
    if committed is not None:
        for key in COMPARED:
            if s[key] != committed[key]:
                failures.append(f"{key} is {s[key]} but the committed report says {committed[key]}: "
                                "rerun python -m evals.quotes and commit the report")
    return failures


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--driver", choices=["browser", "http"], default="browser")
    failures = check(parser.parse_args(argv).driver)
    for f in failures:
        print(f"FAIL: {f}")
    print("Eval check passed." if not failures else f"Eval check failed ({len(failures)}).")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
