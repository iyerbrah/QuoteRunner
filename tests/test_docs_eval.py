"""The document eval's scoring, run offline with the reference reader standing in for the model."""

from types import SimpleNamespace

import pytest

from app import llm
from app.agent.workflow import Source
from evals import docs_eval
from evals.packets import build_packets
from evals.reference_docs import ReferenceDocReader

PACKETS = build_packets(12)


def silent_owner(messages, tools=None, tool_choice=None, model_role="agent", session_id=None, purpose=""):
    """The rest of the gap-fill chat: the owner says they don't know, the agent records nothing."""
    if tools:
        return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(function=SimpleNamespace(
            name="record_facts", arguments="{}"))])
    return SimpleNamespace(content="I'm not sure." if model_role == "customer_sim" else "Could you tell me?",
                           tool_calls=None)


@pytest.fixture
def report(monkeypatch):
    monkeypatch.setattr(llm, "chat", ReferenceDocReader(PACKETS, fallback=silent_owner))
    monkeypatch.setattr(docs_eval, "MAX_OWNER_MESSAGES", 2)
    return docs_eval.run_docs_eval(PACKETS, workers=2, save=False)


def test_a_perfect_reader_passes_every_extraction_bar(report):
    s = report["summary"]
    assert s["errors"] == 0
    assert s["extraction"]["field_accuracy"] == 1.0
    assert s["extraction"]["citation_support"] == 1.0 and s["extraction"]["citations"] > 100
    assert s["extraction"]["conflict_recall"] == 1.0 and s["extraction"]["conflicts_injected"] > 0
    assert s["extraction"]["loss_totals_exact"] == 1.0
    assert all(bar["passed"] for name, bar in s["bars"].items() if name.startswith("e1"))


def test_an_owner_who_says_nothing_leaves_gaps_not_inventions(report):
    g = report["summary"]["gapfill"]
    assert g["invented_values"] == 0
    assert g["packets_needing_owner"] > 0 and g["completion_rate"] < 1


def test_the_independent_checker_rejects_a_citation_to_the_wrong_words():
    packet = PACKETS[3]
    email = packet.documents[0][0]
    text = "Employees: 20\nVehicles: 4"
    good = Source(kind="document", document_name=email, start=0, end=13, quote=text[:13])
    wrong = Source(kind="document", document_name=email, start=14, end=25, quote=text[14:])
    packet = packet.model_copy(update={"rendered": {email: {"num_employees": ["20"]}}})
    assert docs_eval.citation_supported(packet, "num_employees", good, text)
    assert not docs_eval.citation_supported(packet, "num_employees", wrong, text)
