"""The document intake agent, with a perfect reader standing in for the model:
everything after the model (citation checks, merging, conflicts, computed losses) is real."""

import json
import uuid
from datetime import date
from types import SimpleNamespace

import pytest

from app import llm
from app.agent.documents import parse
from app.agent.docs_intake import extract_packet
from evals.packets import build_packets
from evals.reference_docs import ReferenceDocReader

PACKETS = build_packets(20)


def run(packet, monkeypatch, reader=None):
    monkeypatch.setattr(llm, "chat", reader or ReferenceDocReader(PACKETS))
    docs = [(uuid.uuid4().hex[:8], parse(name, data)) for name, data in packet.documents]
    return extract_packet(docs, session_id="t", today=date(2026, 12, 10))


@pytest.mark.parametrize("packet", PACKETS, ids=lambda p: f"packet{p.id}")
def test_a_perfect_reader_gives_every_fact_with_a_source_and_flags_every_conflict(packet, monkeypatch):
    state = run(packet, monkeypatch)
    assert state.dropped == []
    assert set(state.conflicts) == set(packet.conflicts)
    for field in packet.in_documents:
        if field in packet.conflicts:
            assert packet.truth[field] in [c.value for c in state.conflicts[field]]
        else:
            assert state.answers.get(field) == packet.truth[field], field
            assert state.sources[field], field
    extra = set(state.answers) - set(packet.in_documents) - {"industry_category"}
    assert not extra, f"values no document states: {extra}"


def test_losses_are_counted_in_code_inside_the_3_year_window(monkeypatch):
    packet = next(p for p in PACKETS if p.has_loss_run and len(p.claims) > p.truth["prior_claims_3yr"] > 0)
    state = run(packet, monkeypatch)
    assert state.answers["prior_claims_3yr"] == packet.truth["prior_claims_3yr"] < len(packet.claims)
    assert state.answers["total_incurred_3yr"] == packet.truth["total_incurred_3yr"]
    assert state.sources["prior_claims_3yr"][0].kind == "computed"


def fake_reader(answer: dict):
    def chat(messages, tools=None, **kwargs):
        return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(function=SimpleNamespace(
            name="record_facts_with_sources", arguments=json.dumps(answer)))])
    return chat


def test_a_made_up_value_or_quote_is_dropped_with_the_reason(monkeypatch):
    packet = PACKETS[0]
    answer = {"facts": [
        {"field": "num_employees", "value": 40, "quote": "There are 8 of us on payroll"},   # quote says 8
        {"field": "years_in_business", "value": 12, "quote": "We've been in business 12 years"},  # not in the doc
        {"field": "has_pool", "value": True, "quote": "No pool on the premises."},          # read backwards
        {"field": "state", "value": "Narnia", "quote": "Idaho"},                             # not a state
    ], "claims": [{"date_of_loss": "2025-01-01", "incurred_usd": 5000, "status": "open", "quote": "Hi,"}]}
    state = run(packet, monkeypatch, reader=fake_reader(answer))
    assert state.answers == {}
    reasons = {(d.field, d.reason) for d in state.dropped}
    assert ("num_employees", "the quote doesn't state this value") in reasons
    assert ("years_in_business", "quote not found in the document") in reasons
    assert ("has_pool", "the quote doesn't state this value") in reasons
    assert ("state", "not a valid value") in reasons
    assert any(f == "claims" for f, _ in reasons)


def test_unreadable_model_output_gives_gaps_not_guesses(monkeypatch):
    def broken(messages, tools=None, **kwargs):
        return SimpleNamespace(content="sorry", tool_calls=None)
    state = run(PACKETS[0], monkeypatch, reader=broken)
    assert state.answers == {} and state.conflicts == {}


def test_a_loss_run_count_is_never_read_only_computed(monkeypatch):
    packet = next(p for p in PACKETS if p.has_loss_run and p.claims)
    loss_run = next(name for name, _ in packet.documents if name.endswith("loss-run.pdf"))
    reader = ReferenceDocReader(PACKETS)
    original = reader.__call__

    def with_a_wrong_total(messages, tools=None, **kwargs):
        reply = original(messages, tools=tools, **kwargs)
        if loss_run in messages[-1]["content"]:
            answer = json.loads(reply.tool_calls[0].function.arguments)
            answer["facts"].append({"field": "prior_claims_3yr", "value": 9, "quote": "Claims listed"})
            reply.tool_calls[0].function.arguments = json.dumps(answer)
        return reply
    state = run(packet, monkeypatch, reader=with_a_wrong_total)
    assert state.answers["prior_claims_3yr"] == packet.truth["prior_claims_3yr"]


def test_a_name_from_another_document_is_not_a_source_for_the_operations():
    """A loss run that prints only the insured's name can't be the source of the industry or
    description, even when the name was read from the email, not from the loss run itself."""
    from app.agent.docs_intake import DocExtraction, Fact, check
    doc = parse("loss-run.txt", b"LOSS RUN REPORT\nPioneer Roofing Co\nNo losses reported.")
    ext = DocExtraction(facts=[Fact(field="industry_category", value="roofing", quote="Pioneer Roofing Co"),
                               Fact(field="description", value="Pioneer Roofing Co", quote="Pioneer Roofing Co")])
    out = check("d1", doc, ext, names=["Pioneer Roofing Co"])
    assert out.facts == [] and {d.field for d in out.dropped} == {"industry_category", "description"}
    assert {f for f, _, _ in check("d1", doc, ext).facts} == {"industry_category", "description"}  # without the name


def test_the_prompt_says_a_renewal_date_is_the_effective_date():
    """The live miss: "renews on December 24, 2026" was left out because the old rule told the
    model to skip the expiring period's dates, and a renewal date is the day that period ends."""
    from app.agent.docs_intake import EXTRACT_PROMPT
    assert "A renewal date\n  IS the effective date" in EXTRACT_PROMPT
    assert '"renews on December 24, 2026" -> 2026-12-24' in EXTRACT_PROMPT
    assert 'Only a declarations page\'s printed policy period ("Policy period: A to B")' in EXTRACT_PROMPT


def test_a_renewal_date_this_year_is_kept_with_its_email_source(monkeypatch):
    packets = build_packets(30)
    december = next(p for p in packets if p.email_style in ("owner_casual", "forwarded")
                    and p.effective_date.startswith("2026-12"))
    state = run(december, monkeypatch, ReferenceDocReader(packets))
    assert state.answers["effective_date"] == december.effective_date
    source = state.sources["effective_date"][0]
    assert source.document_name.endswith(".eml") and "renews on December" in source.quote
