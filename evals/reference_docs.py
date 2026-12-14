"""
A perfect document reader for tests and the offline PR check: it answers the
record_facts_with_sources tool from the packet generator's own record of what
it wrote where. It stands in for the model, the way reference_mappings.py does
for portal mapping, so everything after the model (citation checks, merging,
conflicts, computed losses) can be tested without an API key.
"""

import json
import re
from types import SimpleNamespace

from evals.packets import Packet

NOT_FACTS = {"city", "start", "claims", "state_name"}


def doc_answer(packet: Packet, filename: str) -> dict:
    facts, claims = [], []
    quotes = packet.quotes.get(filename, {})
    for field, lines in quotes.items():
        if field in NOT_FACTS:
            continue
        value = packet.truth[field] if field in packet.truth else None
        if field in packet.conflicts and filename.endswith("prior-policy.pdf"):
            value = packet.conflicts[field][1]        # the dec page shows last year's figure
        if field == "prior_claims_3yr" and value is None:
            continue
        if field == "prior_claims_3yr" and "No losses" in lines[0]:
            value = 0
        facts.append({"field": field, "value": value, "quote": lines[0]})
        if field == "description":
            facts.append({"field": "industry_category", "value": packet.category, "quote": lines[0]})
    for line, claim in zip(quotes.get("claims", []), packet.claims):
        claims.append({"date_of_loss": claim["date"], "description": claim["type"],
                       "incurred_usd": claim["incurred"], "status": "open" if claim["open"] else "closed",
                       "quote": re.sub(r"\s+", " ", line)})
    return {"facts": facts, "claims": claims}


class ReferenceDocReader:
    """A drop-in for llm.chat that answers document-extraction calls for these packets."""

    def __init__(self, packets: list[Packet], fallback=None):
        self.by_file = {name: p for p in packets for name, _ in p.documents}
        self.fallback = fallback
        self.calls = 0

    def __call__(self, messages, tools=None, tool_choice=None, model_role="agent", session_id=None, purpose=""):
        if tools and tools[0]["function"]["name"] == "record_facts_with_sources":
            self.calls += 1
            filename = re.match(r"Document: (\S+)", messages[-1]["content"]).group(1)
            answer = doc_answer(self.by_file[filename], filename)
            return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(function=SimpleNamespace(
                name="record_facts_with_sources", arguments=json.dumps(answer)))])
        return self.fallback(messages, tools=tools, tool_choice=tool_choice, model_role=model_role,
                             session_id=session_id)
