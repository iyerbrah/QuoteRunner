"""Turning uploaded files into quotable text."""

import pytest

from app.agent.documents import DocumentError, parse
from evals.packets import build_packets, make_pdf


def test_a_generated_packet_parses_into_the_right_kinds():
    packet = next(p for p in build_packets(10) if len(p.documents) == 3)
    kinds = [parse(name, data).kind for name, data in packet.documents]
    assert kinds == ["email", "prior_policy", "loss_run"]


def test_email_headers_and_body_are_kept():
    packet = build_packets(1)[0]
    doc = parse(*packet.documents[0])
    assert doc.text.startswith("From: ") and "Subject: " in doc.text
    assert packet.truth["business_name"] in doc.text


def test_pdf_pages_are_tracked_for_citations():
    data = make_pdf([f"line {i}" for i in range(120)], "LOSS RUN REPORT")   # several pages
    doc = parse("long.pdf", data)
    assert len(doc.page_starts) > 1
    second = doc.page_starts[1]
    assert doc.page_of(0) == 1 and doc.page_of(second) == 2


@pytest.mark.parametrize("name,data,message", [
    ("photo.png", b"\x89PNG....", "Upload a PDF"),
    ("empty.txt", b"   ", "empty"),
    ("broken.pdf", b"%PDF-1.4 not really a pdf", "couldn't be opened"),
])
def test_unreadable_files_are_refused_with_a_reason(name, data, message):
    with pytest.raises(DocumentError, match=message):
        parse(name, data)


def test_an_email_that_mentions_loss_runs_is_still_an_email():
    doc = parse("note.eml", b"From: a@b.example\nSubject: hi\n\nLoss runs attached.")
    assert doc.kind == "email"
