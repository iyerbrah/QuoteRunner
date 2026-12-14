"""
Reads the eval reports (evals/reports/run-N.json) for the public /evals page.

The committed report files are the source, not the local database: they
travel with `git pull`, so the live page shows exactly the runs in the repo,
and anyone can check the page against the JSON on GitHub.
"""

import json
import re
from pathlib import Path
from typing import Optional

REPORTS_DIR = Path(__file__).resolve().parent.parent / "evals" / "reports"
FULL_RUN = 50  # a run must cover this many personas to be the headline
SAMPLE_INDUSTRIES = ["roofing", "daycare", "restaurant"]


def _run_id(path: Path) -> int:
    return int(re.fullmatch(r"run-(\d+)\.json", path.name).group(1))


def all_reports() -> list[dict]:
    """Every report, oldest first."""
    paths = [p for p in REPORTS_DIR.glob("run-*.json") if re.fullmatch(r"run-\d+\.json", p.name)]
    return [json.loads(p.read_text()) for p in sorted(paths, key=_run_id)]


def load_report(run_id: int) -> Optional[dict]:
    path = REPORTS_DIR / f"run-{int(run_id)}.json"  # int(): the URL can't name any other file
    return json.loads(path.read_text()) if path.is_file() else None


def latest_full_run(reports: list[dict]) -> Optional[dict]:
    """The newest run that covered all the personas. Quick partial runs never become the headline."""
    full = [r for r in reports if len(r["config"]["personas"]) >= FULL_RUN]
    return full[-1] if full else None


def latest_quotes_report() -> Optional[dict]:
    """The newest carrier-submission eval (evals/reports/quotes-N.json), without its rows."""
    paths = [p for p in REPORTS_DIR.glob("quotes-*.json") if re.fullmatch(r"quotes-\d+\.json", p.name)]
    if not paths:
        return None
    newest = max(paths, key=lambda p: int(p.stem.split("-")[1]))
    report = json.loads(newest.read_text())
    report.pop("rows", None)
    return report


def find_conversation(report: dict, persona_id: int) -> Optional[dict]:
    return next((c for c in report["conversations"] if c["persona"]["id"] == persona_id), None)


def samples(report: dict) -> list[dict]:
    """One example conversation per main industry: finished, most accurate, lowest id."""
    picks = []
    for industry in SAMPLE_INDUSTRIES:
        candidates = [c for c in report["conversations"] if c["persona"]["category"] == industry]
        if candidates:
            picks.append(min(candidates, key=lambda c: (not c["result"]["completed"],
                                                        -c["result"]["accuracy"], c["persona"]["id"])))
    return picks


# ---------------------------------------------------------------------------
# The broker-side evals (E1/E2 documents, E4 appetite, E5 portals, model choice)
# ---------------------------------------------------------------------------
FULL_PACKETS = 50


def _numbered(prefix: str) -> list[Path]:
    paths = [p for p in REPORTS_DIR.glob(f"{prefix}-*.json") if re.fullmatch(rf"{prefix}-\d+\.json", p.name)]
    return sorted(paths, key=lambda p: int(p.stem.split("-")[1]))


def latest_docs_report() -> Optional[dict]:
    """The newest document eval over all 50 packets, without its per-packet rows."""
    for path in reversed(_numbered("docs")):
        report = json.loads(path.read_text())
        if len(report["packets"]) >= FULL_PACKETS:
            report.pop("packets")
            return report
    return None


def appetite_report() -> Optional[dict]:
    path = REPORTS_DIR / "appetite.json"
    if not path.is_file():
        return None
    report = json.loads(path.read_text())
    report.pop("rows", None)
    return report


def unseen_report() -> Optional[dict]:
    """The newest unseen-portal eval (evals/reports/unseen-N.json, E6), without its rows."""
    paths = _numbered("unseen")
    if not paths:
        return None
    report = json.loads(paths[-1].read_text())
    report.pop("rows", None)
    return report


def model_selection() -> Optional[dict]:
    path = REPORTS_DIR / "model-selection.json"
    return json.loads(path.read_text()) if path.is_file() else None


def headline() -> dict:
    """Everything the How it works and Evals pages summarise; each part may be missing."""
    chat = latest_full_run(all_reports())
    quotes = latest_quotes_report()
    return {"docs": latest_docs_report(), "appetite": appetite_report(),
            "quotes": quotes if quotes and "docs_run" in quotes.get("config", {}) else None,
            "chat": chat, "selection": model_selection(), "unseen": unseen_report()}
