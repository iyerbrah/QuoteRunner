"""The README quotes eval numbers; make sure each one matches the committed reports.

The headline runs are named once, here: change them when new full runs are committed."""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
README = (ROOT / "README.md").read_text()
REPORTS = ROOT / "evals" / "reports"

DOCS = (7, 7)       # the headline docs run (E1, E2): the latest full run on the final code
CHAT = (9, 9)       # the headline chat run (E3)
QUOTES = (12, 12)   # the headline portal run (E5)


def load(name: str) -> dict:
    return json.loads((REPORTS / name).read_text())


def pct(x, digits=1):
    return f"{x * 100:.{digits}f}%"


def rng(a, b, fmt):
    """How the README writes the result of two runs: one value if they agree, else low–high."""
    lo, hi = sorted([a, b])
    return fmt(lo) if fmt(lo) == fmt(hi) else f"{fmt(lo)}–{fmt(hi)}"


def row(prefix: str) -> str:
    return next(line for line in README.splitlines() if line.startswith(prefix))


def test_the_pinned_model_and_the_bakeoff_table():
    from app import config
    selection = load("model-selection.json")
    assert selection["chosen"]["model"] == config.PRODUCTION_MODEL
    for c in selection["candidates"]:
        line = row(f"| `{c['model']}`")
        assert f"${c['cost_usd']:.3f}" in line and ("**pass**" if c["passed"] else "fail") in line
        assert ("(pinned)" in line) == (c["model"] == config.PRODUCTION_MODEL)


def test_docs_headline_matches_the_two_runs():
    a, b = (load(f"docs-{n}.json")["summary"] for n in DOCS)
    e = lambda s: s["extraction"]
    g = lambda s: s["gapfill"]
    assert a["all_bars_passed"] and b["all_bars_passed"]
    assert f"**{rng(e(a)['field_accuracy'], e(b)['field_accuracy'], pct)}** of {e(a)['values_scored']}" in README
    assert f"**{rng(e(a)['citation_support'], e(b)['citation_support'], pct)}** of" in README
    assert f"**{rng(e(a)['invented_values'], e(b)['invented_values'], str)}** invented" in README
    assert f"**{rng(g(a)['application_accuracy'], g(b)['application_accuracy'], pct)}** right" in README
    cost = lambda s: e(s)["avg_cost_usd"] + g(s)["avg_cost_agent_usd"]
    assert f"**{rng(cost(a), cost(b), lambda x: f'${x:.4f}')}**" in README


def test_every_docs_run_is_in_the_history():
    for path in REPORTS.glob("docs-*.json"):
        n = int(path.stem.split("-")[1])
        s = json.loads(path.read_text())["summary"]
        line = row(f"| docs {n} |")
        assert pct(s["extraction"]["field_accuracy"]) in line and pct(s["extraction"]["citation_support"]) in line
        assert line.rstrip().endswith("pass |" if s["all_bars_passed"] else "fail |")


def test_chat_headline_and_history():
    a, b = (load(f"run-{n}.json")["summary"] for n in CHAT)
    assert f"**{rng(a['field_accuracy'], b['field_accuracy'], pct)}**" in README
    assert f"**{rng(a['completion_rate'], b['completion_rate'], lambda x: pct(x, 0))}**" in README
    assert f"**{rng(a['avg_questions'], b['avg_questions'], lambda x: f'{x:.1f}')}** on average" in README
    for n in (2, 3, 4, *CHAT):
        s = load(f"run-{n}.json")["summary"]
        line = row(f"| run {n} |")
        assert pct(s["field_accuracy"]) in line and f"| {s['invented_values']} |" in line
        assert pct(s["completion_rate"], 0) in line and f"{s['avg_questions']:.1f}" in line


def test_appetite_numbers():
    a = load("appetite.json")["summary"]
    assert f"Quotes lost by skipping a carrier | **{a['skipped_but_quoted']}** |" in README
    assert f"**{pct(a['hit_ratio_send_only'], 0)}** sending by appetite, {pct(a['hit_ratio_send_all'], 0)}" in README


def test_quotes_headline_and_history():
    a, b = (load(f"quotes-{n}.json")["summary"] for n in QUOTES)
    assert f"**{rng(a['values_as_approved'], b['values_as_approved'], pct)}** of" in README
    assert f"**{rng(a['values_correct'], b['values_correct'], pct)}**" in README
    assert f"**{rng(a['invented_at_carrier'], b['invented_at_carrier'], str)}** across {a['submissions']}" in README
    assert f"**{rng(a['recovered'], b['recovered'], str)}** (sessions" in README
    for path in REPORTS.glob("quotes-*.json"):
        n = int(path.stem.split("-")[1])
        s = json.loads(path.read_text())["summary"]
        line = row(f"| quotes {n} |")
        assert pct(s["values_correct"]) in line and f"| {s['invented_at_carrier']} |" in line


def test_readme_links_point_at_real_files():
    for path in re.findall(r"\]\(((?:docs|app|evals|tests|deploy|\.github)[^)#]*|LICENSE|pyproject\.toml)\)", README):
        assert (ROOT / path).exists(), path


def test_test_count_in_the_readme_is_current():
    import subprocess, sys
    out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q"], cwd=ROOT,
                         capture_output=True, text=True).stdout
    count = int(re.search(r"(\d+) tests? collected", out).group(1))
    assert f"{count} tests" in README


def test_the_architecture_diagram_is_the_one_the_site_shows():
    assert "](docs/architecture.svg)" in README
    from app.routes import pages
    assert pages.ARCHITECTURE == ROOT / "docs" / "architecture.svg"


def sprint_row(report: str) -> str:
    section = README.split("### New this sprint", 1)[1].split("\n### ", 1)[0]
    return next(line for line in section.splitlines() if f"(evals/reports/{report})" in line)


def test_owner_chat_cases_match_the_report():
    s = load("owner-cases-2.json")["summary"]
    line = sprint_row("owner-cases-2.json")
    assert f"**{s['passed']} of {s['cases']}** passed" in line
    assert f"**${s['cost_agent_usd']:.4f}**" in line
    for case in s["failed"]:          # every miss is quoted in the README, in the owner's words
        says = next(r["says"] for r in load("owner-cases-2.json")["results"] if r["case"] == case)
        assert f'"{says}"' in README, case
    from app import config
    assert load("owner-cases-2.json")["config"]["models"]["customer_sim"] == config.SIM_MODEL
    assert f"`{config.SIM_MODEL}`" in README and config.SIM_MODEL != config.PRODUCTION_MODEL


def test_advice_memo_matches_the_report():
    s = load("advice-2.json")["summary"]
    line = sprint_row("advice-2.json")
    assert f"**{s['true_positives']} of {s['n_expected']}** expected flags raised" in line
    assert f"**{len(s['extra'])}** extra" in line
    assert f"**{s['recommendations_correct']} of {s['cases']}** cases" in line


def test_unseen_portal_matches_the_report():
    s = load("unseen-2.json")["summary"]
    line = sprint_row("unseen-2.json")
    assert f"**{s['statuses_as_the_rules_dictate']} of {s['packets']}** outcomes" in line
    assert f"**{s['premiums_matching_the_rating']} of {s['expected_quotes']}** premiums" in line
    assert f"**{s['values_as_approved']} of {s['values_sent']}** values as approved" in line
    assert f"**{s['invented_values']}** invented" in line and f"**{s['refused_actions']}** steps refused" in line
    assert f"**{s['misses']}** miss" in line
    assert f"**${s['cost_usd']:.4f}**" in line


def test_followups_match_the_report():
    s = load("followups-1.json")["summary"]
    line = sprint_row("followups-1.json")
    assert f"**{s['cases']}** questions from **{s['businesses_with_a_question']} of {s['businesses']}** businesses" in line
    assert f"**{s['checks_passed']} of {s['checks_run']}** checks passed" in line
    assert f"**{s['invented_after_resubmit']}** invented" in line
    assert f"**{s['businesses_quoted_only_after_a_followup']}** businesses quoted only after" in line
    assert f"**{s['asked_again_for_a_fact_already_answered']}** asked again" in line
    assert f"**${s['cost_usd']:.4f}**" in line
    assert f"{s['values_correct_after_resubmit']:.1%} of {s['values_checked_after_resubmit']} values" in README
