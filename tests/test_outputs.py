"""The broker's take-aways: the application PDF, the quote comparison, and the metrics."""

import csv
import io

import pdfplumber
import pytest
from fastapi.testclient import TestClient

from app import config, llm
from app.agent import outputs
from app.agent.submit_browser import HttpDriver
from app.agent.workflow import Source, SubmissionState
from app.main import app
from app.routes import broker
from evals.packets import build_packets
from evals.reference_docs import ReferenceDocReader
from fakes import FakeLLM


def pdf_text(data: bytes) -> str:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


STATE = SubmissionState(
    answers={"business_name": "Ace Roofing", "limit_per_occurrence": 2_000_000, "limit_aggregate": 4_000_000,
             "deductible": 1000, "annual_revenue_usd": 900_000},
    sources={"annual_revenue_usd": [Source(kind="document", document_name="ace-email.eml", document_kind="Email",
                                           quote="about $900k a year")]},
    unknown=["num_vehicles"],
    quotes=[
        {"carrier": "harborline", "carrier_name": "Harborline Specialty", "status": "quoted", "premium": 21_000,
         "reference": "HS-1", "limit_per_occurrence": 1_000_000, "limit_aggregate": 2_000_000, "deductible": 1000,
         "exclusions": ["Work above 3 stories"], "notes": ["Limits capped at $1,000,000 / $2,000,000"],
         "expires_on": "01/12/2027", "retried": ""},
        {"carrier": "ridgeline", "carrier_name": "Ridgeline Contractors", "status": "quoted", "premium": 14_000,
         "reference": "RC-2", "limit_per_occurrence": 2_000_000, "limit_aggregate": 4_000_000, "deductible": 2500,
         "exclusions": [], "notes": [], "expires_on": "01/12/2027",
         "retried": "Declined at a $1,000 deductible; resubmitted with $2,500, within the approved $5,000."},
        {"carrier": "granite", "carrier_name": "Granite Mutual", "status": "declined", "reason": "Above 40 ft."},
    ],
    timing={"created": "2026-12-14T10:00:00+00:00", "extracted": "2026-12-14T10:00:12+00:00",
            "approved": "2026-12-14T10:06:00+00:00", "submit_started": "2026-12-14T10:06:10+00:00",
            "submitted": "2026-12-14T10:07:10+00:00"},
    appetite={"granite": {"decision": "send"}, "lakeside": {"decision": "skip"}},
)


def test_the_comparison_flags_what_differs_from_the_request_and_recommends_nothing():
    c = outputs.comparison(STATE)
    assert [r["carrier"] for r in c["rows"]] == ["Ridgeline Contractors", "Harborline Specialty", "Granite Mutual"]
    ridge, harbor = c["rows"][0], c["rows"][1]
    assert ridge["flags"] == {"deductible": "higher"}
    assert harbor["flags"] == {"limit_per_occurrence": "lower", "limit_aggregate": "lower"}
    assert c["quoted"] == 2


def test_the_csv_has_the_request_then_one_row_per_carrier():
    rows = list(csv.reader(io.StringIO(outputs.comparison_csv(STATE))))
    assert rows[0] == outputs.CSV_COLUMNS
    assert rows[1][0] == "(requested)" and rows[1][3] == "2000000"
    assert rows[2][:3] == ["Ridgeline Contractors", "quoted", "14000"] and "resubmitted" in rows[2][7]


def test_the_comparison_pdf_reads_back():
    text = pdf_text(outputs.comparison_pdf("Ace Roofing", STATE))
    assert "Quote comparison" in text and "$14,000" in text and "Work above 3 stories" in text
    assert "doesn't recommend" in text


def test_the_application_pdf_shows_values_with_their_sources_and_says_if_it_is_a_draft():
    sections = [("Business", ["business_name", "annual_revenue_usd", "num_vehicles", "fein"])]
    text = pdf_text(outputs.application_pdf("Ace Roofing", sections, STATE, None))
    assert "DRAFT" in text and "$900,000" in text and "Email" in text
    assert "Not known" in text and "missing" in text
    approved = pdf_text(outputs.application_pdf("Ace Roofing", sections, STATE, "2026-12-14T10:06:00"))
    assert "Approved by the broker 2026-12-14" in approved


def test_metrics_per_submission():
    m = outputs.submission_metrics(STATE, cost_usd=0.0031)
    assert m["end_to_end_minutes"] == 7.17 and m["agent_minutes"] == 1.2      # 12 s reading + 60 s submitting
    assert (m["carriers_sent"], m["quotes"], m["hit_ratio"], m["skipped"]) == (3, 2, 0.67, 1)


def test_desk_metrics_claim_no_time_saved_without_a_measured_baseline():
    desk = outputs.desk_metrics([outputs.submission_metrics(STATE, 0.003)], None)
    assert desk["baseline_minutes"] is None and desk["median_end_to_end_minutes"] == 7.17
    assert outputs.desk_metrics([], None)["average_cost_usd"] is None


# --- Through the web app -----------------------------------------------------------
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(llm, "chat", ReferenceDocReader(build_packets(), fallback=FakeLLM()))
    monkeypatch.setattr(config, "SUBMIT_IN_BACKGROUND", False)
    monkeypatch.setattr(broker, "make_driver", lambda: HttpDriver(TestClient(app)))
    monkeypatch.setattr("app.routes.portals.time.sleep", lambda s: None)
    return TestClient(app)


def test_downloads_for_a_submitted_sample(client):
    from test_broker import approved
    view = approved(client, "restaurant")
    sid = view["id"]
    client.post(f"/api/submissions/{sid}/submit")
    pdf = client.get(f"/submissions/{sid}/application.pdf")
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert "Approved by the broker" in pdf_text(pdf.content)
    page = client.get(f"/submissions/{sid}/compare")
    assert page.status_code == 200 and "Quote comparison" in page.text
    csv_res = client.get(f"/submissions/{sid}/compare.csv")
    assert csv_res.headers["content-type"].startswith("text/csv") and "attachment" in csv_res.headers["content-disposition"]
    assert client.get(f"/submissions/{sid}/compare.pdf").content.startswith(b"%PDF")
    assert client.get(f"/submissions/{sid}/compare.txt").status_code == 404
    assert TestClient(app).get(f"/submissions/{sid}/application.pdf").status_code == 404   # another workspace
    home = client.get("/").text
    assert "median minutes" in home and "baseline hasn't been measured" in home
