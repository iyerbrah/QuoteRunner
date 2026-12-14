"""Public eval results, read-only from the committed report files."""

from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app import eval_reports
from app.agent.intake import format_value, label
from app.web import not_found, templates

router = APIRouter()

RESULT_ORDER = {"invented": 0, "wrong": 1, "missed": 2, "correct": 3}


@router.get("/evals", response_class=HTMLResponse)
def evals_page(request: Request, run: Optional[int] = None):
    reports = eval_reports.all_reports()
    report = eval_reports.load_report(run) if run is not None else eval_reports.latest_full_run(reports)
    if run is not None and report is None:
        return not_found(request, f"There is no eval run {run}.")
    per_field = []
    if report:
        per_field = sorted(({"field": f, **counts} for f, counts in report["summary"]["per_field"].items()),
                           key=lambda row: (row["accuracy"], row["field"]))  # weakest fields first
    return templates.TemplateResponse(request, "evals.html", {
        "active": "evals", "report": report, "is_latest": run is None, "history": reports,
        "quotes": eval_reports.latest_quotes_report(),
        "full_run": eval_reports.FULL_RUN,
        "samples": eval_reports.samples(report) if report else [], "per_field": per_field,
        "h": eval_reports.headline(),
    })


def result_rows(convo: dict) -> list[dict]:
    """One row per scored field: what was true, what the agent recorded, and the verdict."""
    persona, result, answers = convo["persona"], convo["result"], convo["answers"]
    rows = []
    for field, verdict in result["fields"].items():
        if field in persona["unknown"]:
            truth = "doesn't know"
        elif field in persona["truth"]:
            truth = format_value(field, persona["truth"][field])
        else:
            truth = "doesn't apply"
        recorded = format_value(field, answers[field]) if field in answers else "—"
        rows.append({"label": label(field), "truth": truth, "recorded": recorded, "result": verdict})
    return sorted(rows, key=lambda row: RESULT_ORDER[row["result"]])


@router.get("/evals/runs/{run_id}/{persona_id}", response_class=HTMLResponse)
def transcript_page(request: Request, run_id: int, persona_id: int):
    report = eval_reports.load_report(run_id)
    convo = eval_reports.find_conversation(report, persona_id) if report else None
    if convo is None:
        return not_found(request, "That conversation doesn't exist.")
    return templates.TemplateResponse(request, "transcript.html", {
        "active": "evals", "report": report, "convo": convo, "rows": result_rows(convo),
    })


