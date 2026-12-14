"""
What the broker takes away from a submission, built in code from the approved
application and the carriers' answers (no LLM):

  application_pdf   an ACORD 125-style application, in our own layout (the
                    official ACORD form is copyrighted), every value with its source
  comparison        the quotes side by side against what was requested:
                    premium, limits, deductible, exclusions, notes, expiry.
                    Differences from the request are flagged; nothing is recommended.
  metrics           minutes, cost and hit ratio, per submission and for the desk
"""

import csv
import io
from datetime import datetime
from typing import Optional

from fpdf import FPDF

from app.agent.intake import format_value, label
from app.agent.workflow import SubmissionState
from app.carriers import CARRIERS

FONT = "Helvetica"


def latin(text) -> str:
    """fpdf's built-in fonts are Latin-1: swap the few characters we use that aren't."""
    text = str(text)
    for a, b in (("“", '"'), ("”", '"'), ("‘", "'"), ("’", "'"), ("–", "-"), ("—", "-"), ("…", "..."),
                 ("→", "->"), ("·", "-"), ("≥", ">="), ("↺", "")):
        text = text.replace(a, b)
    return text.encode("latin-1", "replace").decode("latin-1")


class _Doc(FPDF):
    def __init__(self, title: str, subtitle: str):
        super().__init__(format="Letter")
        self.title_text, self.subtitle = title, subtitle
        self.set_creation_date(datetime(2026, 1, 1))     # byte-stable output for the same input
        self.set_auto_page_break(True, margin=16)
        self.add_page()

    def header(self):
        self.set_font(FONT, "B", 13)
        self.cell(0, 7, latin(self.title_text), new_x="LMARGIN", new_y="NEXT")
        self.set_font(FONT, "", 9)
        self.set_text_color(90, 90, 90)
        self.cell(0, 5, latin(self.subtitle), new_x="LMARGIN", new_y="NEXT")
        self.set_text_color(0, 0, 0)
        self.ln(3)

    def footer(self):
        self.set_y(-12)
        self.set_font(FONT, "", 7)
        self.set_text_color(120, 120, 120)
        self.cell(0, 5, latin("QuoteRunner demo. Fictional businesses and carriers; not an ACORD form; nothing is bound; "
                              f"not an offer of insurance. Page {self.page_no()}"), align="C")

    def section(self, title: str):
        self.ln(2)
        self.set_fill_color(230, 234, 246)   # Carbon tint (docs/DESIGN.md)
        self.set_font(FONT, "B", 10)
        self.cell(0, 6, latin(title), fill=True, new_x="LMARGIN", new_y="NEXT")
        self.ln(1)

    def row(self, name: str, value: str, source: str = ""):
        self.set_font(FONT, "", 9)
        self.set_text_color(90, 90, 90)
        self.cell(58, 5, latin(name))
        self.set_text_color(0, 0, 0)
        self.set_font(FONT, "B", 9)
        self.cell(72, 5, latin(value)[:60])
        self.set_font(FONT, "", 7.5)
        self.set_text_color(90, 90, 90)
        self.cell(0, 5, latin(source)[:60], new_x="LMARGIN", new_y="NEXT")
        self.set_text_color(0, 0, 0)

    def table(self, headers: list[str], rows: list[list[str]], widths: list[float]):
        self.set_font(FONT, "B", 8)
        for h, w in zip(headers, widths):
            self.cell(w, 5, latin(h), border="B")
        self.ln()
        self.set_font(FONT, "", 8)
        for r in rows:
            for v, w in zip(r, widths):
                self.cell(w, 5, latin(v)[:int(w / 1.6)])
            self.ln()


# ---------------------------------------------------------------------------
# ACORD 125-style application
# ---------------------------------------------------------------------------
def source_text(state: SubmissionState, field: str) -> str:
    sources = state.sources.get(field, [])
    return sources[-1].short() if sources else ""


def application_pdf(name: str, sections: list[tuple[str, list[str]]], state: SubmissionState,
                    approved_at: Optional[str]) -> bytes:
    """sections: (title, fields) in the review page's order."""
    status = f"Approved by the broker {approved_at[:10]}" if approved_at else "DRAFT: not yet approved by a broker"
    pdf = _Doc("Commercial insurance application (ACORD 125-style)", f"{name} - {status}")
    for title, fields in sections:
        pdf.section(title)
        for f in fields:
            if f in state.answers:
                pdf.row(label(f), format_value(f, state.answers[f]), source_text(state, f))
            elif f in state.unknown:
                pdf.row(label(f), "Not known", "marked unknown")
            elif f in state.conflicts:
                pdf.row(label(f), "Unresolved: the documents disagree", "")
            else:
                pdf.row(label(f), "-", "missing")
        if title == "Loss history" and state.claims:
            pdf.ln(1)
            pdf.table(["Date of loss", "Claim", "Status", "Incurred"],
                      [[c.date_of_loss, c.description, c.status, f"${c.incurred_usd:,}"] for c in state.claims],
                      [30, 100, 25, 30])
    pdf.section("Sources")
    pdf.set_font(FONT, "", 8)
    pdf.multi_cell(0, 4, latin("Each value's source is shown beside it: the document and page it was read from "
                               "(the quote was checked against the document's text in code), the owner's chat "
                               "message, a broker's edit, or a computation from the loss run."))
    return bytes(pdf.output())


# ---------------------------------------------------------------------------
# Quote comparison
# ---------------------------------------------------------------------------
def money(v) -> str:
    return f"${v:,}" if isinstance(v, int) else "-"


def comparison(state: SubmissionState) -> dict:
    """Each carrier's answer against the request. A cell is flagged when it differs."""
    want = {k: state.answers.get(k) for k in ("limit_per_occurrence", "limit_aggregate", "deductible")}
    rows = []
    order = {"quoted": 0, "declined": 1, "needs_info": 2, "not_offered": 3, "error": 4}
    for q in sorted(state.quotes, key=lambda q: (order.get(q["status"], 9), q.get("premium") or 0)):
        quoted = q["status"] == "quoted"
        flags = {}
        if quoted:
            for k in want:
                if want[k] is not None and q.get(k) is not None and q[k] != want[k]:
                    flags[k] = "lower" if q[k] < want[k] else "higher"
        rows.append({
            "carrier": q["carrier_name"], "slug": q["carrier"], "status": q["status"],
            "premium": q.get("premium"), "reference": q.get("reference", ""),
            "limit_per_occurrence": q.get("limit_per_occurrence"), "limit_aggregate": q.get("limit_aggregate"),
            "deductible": q.get("deductible"), "exclusions": q.get("exclusions", []), "notes": q.get("notes", []),
            "expires_on": q.get("expires_on", ""), "reason": q.get("reason", ""), "retried": q.get("retried", ""),
            "flags": flags,
        })
    return {"requested": want, "rows": rows, "quoted": sum(r["status"] == "quoted" for r in rows)}


CSV_COLUMNS = ["carrier", "status", "premium", "limit_per_occurrence", "limit_aggregate", "deductible",
               "exclusions", "notes", "expires_on", "reference", "reason"]


def comparison_csv(state: SubmissionState) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    requested = comparison(state)["requested"]
    writer.writerow(["(requested)", "", "", requested["limit_per_occurrence"], requested["limit_aggregate"],
                     requested["deductible"], "", "", "", "", ""])
    for r in comparison(state)["rows"]:
        writer.writerow([r["carrier"], r["status"], r["premium"] or "", r["limit_per_occurrence"] or "",
                         r["limit_aggregate"] or "", r["deductible"] or "", "; ".join(r["exclusions"]),
                         "; ".join(r["notes"] + ([r["retried"]] if r["retried"] else [])), r["expires_on"],
                         r["reference"], r["reason"]])
    return out.getvalue()


def comparison_pdf(name: str, state: SubmissionState) -> bytes:
    data = comparison(state)
    req = data["requested"]
    pdf = _Doc("Quote comparison", f"{name} - requested {money(req['limit_per_occurrence'])} / "
                                   f"{money(req['limit_aggregate'])}, {money(req['deductible'])} deductible")
    pdf.table(["Carrier", "Status", "Premium", "Each occ.", "Aggregate", "Deductible", "Valid until"],
              [[r["carrier"], r["status"].replace("_", " "), money(r["premium"]),
                money(r["limit_per_occurrence"]) + (" *" if "limit_per_occurrence" in r["flags"] else ""),
                money(r["limit_aggregate"]) + (" *" if "limit_aggregate" in r["flags"] else ""),
                money(r["deductible"]) + (" *" if "deductible" in r["flags"] else ""), r["expires_on"]]
               for r in data["rows"]], [42, 24, 22, 26, 26, 24, 22])
    pdf.set_font(FONT, "", 7.5)
    pdf.cell(0, 5, "* differs from what was requested", new_x="LMARGIN", new_y="NEXT")
    for r in data["rows"]:
        pdf.section(f"{r['carrier']} - {r['status'].replace('_', ' ')}" + (f" - {r['reference']}" if r["reference"] else ""))
        pdf.set_font(FONT, "", 8.5)
        lines = []
        if r["exclusions"]:
            lines.append("Exclusions: " + "; ".join(r["exclusions"]))
        lines += [f"Note: {n}" for n in r["notes"]]
        if r["retried"]:
            lines.append(r["retried"])
        if r["reason"] and r["status"] != "quoted":
            lines.append(r["reason"])
        for line in lines or ["No exclusions or notes."]:
            pdf.multi_cell(0, 4.5, latin(line), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_font(FONT, "I", 8)
    pdf.multi_cell(0, 4, latin("Shown as each carrier's portal returned it. QuoteRunner doesn't recommend a quote: "
                               "the broker and client choose."))
    return bytes(pdf.output())


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------
def _at(state: SubmissionState, key: str) -> Optional[datetime]:
    value = state.timing.get(key)
    return datetime.fromisoformat(value) if value else None


def minutes_between(a: Optional[datetime], b: Optional[datetime]) -> Optional[float]:
    return round((b - a).total_seconds() / 60, 2) if a and b else None


def submission_metrics(state: SubmissionState, cost_usd: float) -> dict:
    """Agent time (reading documents, submitting) and broker time (from the packet arriving to
    approval, which includes waiting on the owner), cost, and the hit ratio of what was sent."""
    created, extracted = _at(state, "created"), _at(state, "extracted")
    approved, started, submitted = _at(state, "approved"), _at(state, "submit_started"), _at(state, "submitted")
    sent = [q for q in state.quotes if q["status"] in ("quoted", "declined")]
    quoted = [q for q in sent if q["status"] == "quoted"]
    return {
        "agent_minutes": round((minutes_between(created, extracted) or 0) + (minutes_between(started, submitted) or 0), 2),
        "to_approval_minutes": minutes_between(created, approved),
        "end_to_end_minutes": minutes_between(created, submitted),
        "cost_usd": round(cost_usd, 4),
        "carriers_sent": len(sent),
        "quotes": len(quoted),
        "hit_ratio": round(len(quoted) / len(sent), 2) if sent else None,
        "skipped": sum(v.get("decision") == "skip" for v in state.appetite.values()),
    }


def desk_metrics(per_submission: list[dict], baseline: Optional[dict]) -> dict:
    done = [m for m in per_submission if m["end_to_end_minutes"] is not None]
    sent = sum(m["carriers_sent"] for m in per_submission)
    quotes = sum(m["quotes"] for m in per_submission)
    out = {
        "submissions": len(per_submission),
        "submitted": len(done),
        "median_end_to_end_minutes": _median([m["end_to_end_minutes"] for m in done]),
        "median_agent_minutes": _median([m["agent_minutes"] for m in done]),
        "average_cost_usd": round(sum(m["cost_usd"] for m in per_submission) / len(per_submission), 4)
        if per_submission else None,
        "hit_ratio": round(quotes / sent, 2) if sent else None,
        "quotes": quotes,
        "baseline_minutes": baseline.get("median_minutes") if baseline else None,
    }
    return out


def _median(values: list[float]) -> Optional[float]:
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    mid = len(values) // 2
    return round(values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2, 2)


def carrier_names() -> dict[str, str]:
    return {slug: c.name for slug, c in CARRIERS.items()}
