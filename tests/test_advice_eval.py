"""The committed advice eval report is valid and matches what the rules return today."""

import json

from evals import advice_eval

REPORT = advice_eval.REPORTS_DIR / "advice-1.json"


def test_the_report_is_valid_and_its_numbers_add_up():
    report = json.loads(REPORT.read_text())
    s, cases = report["summary"], report["cases"]
    assert s["cases"] == len(cases) == len(advice_eval.CASES)
    assert s["n_expected"] == sum(len(c["expected"]) for c in cases)
    assert s["n_got"] == sum(len(c["got"]) for c in cases)
    assert s["true_positives"] == sum(len(set(c["expected"]) & set(c["got"])) for c in cases)
    assert s["precision"] == s["true_positives"] / s["n_got"]
    assert s["recall"] == s["true_positives"] / s["n_expected"]
    assert s["recommendations_correct"] == sum(c["recommendation_ok"] for c in cases)
    for c in cases:
        assert c["missed"] == sorted(set(c["expected"]) - set(c["got"]))
        assert c["extra"] == sorted(set(c["got"]) - set(c["expected"]))
    assert report["limitations"]


def test_the_report_is_current():
    """Rules changed? Re-run python -m evals.advice_eval and commit the new report."""
    committed = json.loads(sorted(advice_eval.REPORTS_DIR.glob("advice-*.json"))[-1].read_text())
    fresh = advice_eval.run_eval()
    assert [(c["id"], c["got"], c["recommend_got"]) for c in fresh["cases"]] == \
        [(c["id"], c["got"], c["recommend_got"]) for c in committed["cases"]]


def test_the_live_golden_kitchen_case_is_in_it():
    case = next(c for c in advice_eval.CASES if c.id == "restaurant")
    granite = next(q for q in case.quotes if q["carrier"] == "granite")
    assert (granite["premium"], granite["expires_on"]) == (8_880, "01/13/2027")
    report = json.loads(REPORT.read_text())
    got = next(c for c in report["cases"] if c["id"] == "restaurant")["got"]
    assert {"quote_expires_before_effective:granite", "premium_far_below_expiring:granite", "open_claims"} <= set(got)
