"""
The document evals: the real agent reads generated submission packets, and
everything it produces is scored against the packet's ground truth.

E1  Extraction (per packet)
    - every value the documents state: correct, wrong or missed
    - invented: a value for a field no document states
    - citations: every document source must point at text that really states
      the value. Judged by an independent checker: the generator recorded the
      exact text it wrote for each fact in each file, and the cited span must
      contain it. This doesn't use the agent's own citation code.
    - conflicts: the injected ones must be flagged with both values;
      a conflict on any other field counts as a false conflict
    - loss totals: claims in 3 years, losses incurred and open claims exact

E2  Owner gap-fill (per packet, continuing from E1)
    A simulated broker settles conflicts (taking the email, the newest
    document), then a simulated owner (the same customer simulator as the chat
    eval, playing this packet's persona) answers the gap-fill chat.
    - the finished application is scored field by field like the chat eval
    - invented: a value for a fact the owner didn't know and no document states

  .venv/bin/python -m evals.docs_eval --limit 10          the smoke set
  .venv/bin/python -m evals.docs_eval                     all 50 packets
  .venv/bin/python -m evals.docs_eval --model gpt-5.4-mini --note "bake-off"
"""

import argparse
import json
import re
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from pathlib import Path

from app import config, llm
from app.agent import owner_chat
from app.agent.documents import parse
from app.agent.docs_intake import extract_packet
from app.agent.workflow import Source, SubmissionState, set_answer
from evals.customer_sim import next_customer_message
from evals.packets import SEED, Packet, build_packets
from evals.personas import build_personas
from evals.run import git_commit
from evals.score import same

REPORTS_DIR = Path(__file__).parent / "reports"
TODAY = date(2026, 12, 10)
MAX_OWNER_MESSAGES = 12
NOT_SCORED = {"description"}          # free text: no single right answer (still must be cited)
LOSS_FIELDS = ["prior_claims_3yr", "total_incurred_3yr", "open_claims"]


# ---------------------------------------------------------------------------
# The independent citation checker
# ---------------------------------------------------------------------------
def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def citation_supported(packet: Packet, field: str, source: Source, doc_text: str) -> bool:
    """Does the cited span contain the exact text the generator wrote for this fact in this file?"""
    span = squash(doc_text[source.start:source.end])
    written = packet.rendered.get(source.document_name, {})
    expected = written.get(field, [])
    if field == "industry_category":     # the description, or a sentence the generator wrote that names it
        expected = written.get("description", []) + expected
    return any(squash(str(text)) in span for text in expected)


# ---------------------------------------------------------------------------
# E1: extraction
# ---------------------------------------------------------------------------
def expected_fields(packet: Packet) -> set[str]:
    fields = set(packet.in_documents)
    if "description" in fields:
        fields.add("industry_category")
    return fields


def score_extraction(packet: Packet, state: SubmissionState, texts: dict[str, str]) -> dict:
    expected = expected_fields(packet)
    fields = {}
    for field in sorted(expected - set(packet.conflicts) - NOT_SCORED):
        if field in state.conflicts:
            fields[field] = "false_conflict"
        elif field not in state.answers:
            fields[field] = "missed"
        else:
            fields[field] = "correct" if same(field, state.answers[field], packet.truth[field]) else "wrong"
    invented = sorted(f for f in state.answers if f not in expected)

    conflicts = {}
    for field, (current, stale) in packet.conflicts.items():
        values = [c.value for c in state.conflicts.get(field, [])]
        conflicts[field] = current in values and stale in values

    citations, unsupported = 0, []
    for field, sources in state.sources.items():
        for source in sources:
            if source.kind != "document":
                continue
            citations += 1
            if not citation_supported(packet, field, source, texts[source.document_id]):
                unsupported.append({"field": field, "file": source.document_name, "quote": source.quote[:200]})
    for candidates in state.conflicts.values():
        for c in candidates:
            for source in c.sources:
                if source.kind == "document":
                    citations += 1
                    field = next(f for f, cs in state.conflicts.items() if c in cs)
                    if not citation_supported(packet, field, source, texts[source.document_id]):
                        unsupported.append({"field": field, "file": source.document_name,
                                            "quote": source.quote[:200]})

    loss_exact = None
    if packet.has_loss_run:
        loss_exact = all(state.answers.get(f) == packet.truth[f] and f not in state.conflicts for f in LOSS_FIELDS)

    scored = list(fields)
    return {
        "fields": fields,
        "accuracy": sum(r == "correct" for r in fields.values()) / len(scored) if scored else 1.0,
        "invented": invented,
        "wrong": [f for f, r in fields.items() if r == "wrong"],
        "missed": [f for f, r in fields.items() if r == "missed"],
        "false_conflicts": [f for f, r in fields.items() if r == "false_conflict"],
        "conflicts": conflicts,
        "citations": citations,
        "unsupported_citations": unsupported,
        "loss_totals_exact": loss_exact,
        "dropped": [d.model_dump() for d in state.dropped],
    }


# ---------------------------------------------------------------------------
# E2: the simulated broker and owner
# ---------------------------------------------------------------------------
def broker_settles_conflicts(state: SubmissionState) -> None:
    """The simulated broker takes the email's value (the newest document), else the first."""
    for field, candidates in list(state.conflicts.items()):
        chosen = next((c for c in candidates if any(s.document_kind == "Email" for s in c.sources)), candidates[0])
        state.conflicts.pop(field)
        for source in chosen.sources:
            set_answer(state, field, chosen.value, source)
        state.sources[field].append(Source(kind="broker", note="eval: took the email's value"))


def score_application(packet: Packet, persona, state: SubmissionState) -> dict:
    """The finished application against the truth, for the owner's fields."""
    in_docs = expected_fields(packet)
    fields = {}
    for field in persona.expected_fields():
        if field in NOT_SCORED:
            continue
        got = state.answers.get(field)
        knowable = field not in persona.unknown or field in in_docs
        if not knowable:
            fields[field] = "correct" if got is None else "invented"
        elif got is None:
            fields[field] = "missed"
        else:
            fields[field] = "correct" if same(field, got, packet.truth[field]) else "wrong"
    inapplicable = [f for f in state.answers if f not in persona.expected_fields() and f not in in_docs
                    and f not in packet.truth]
    for field in inapplicable:
        fields[field] = "invented"
    scored = [f for f in fields if f not in inapplicable]
    return {
        "fields": fields,
        "accuracy": sum(fields[f] == "correct" for f in scored) / len(scored),
        "invented": [f for f, r in fields.items() if r == "invented"],
        "wrong": [f for f, r in fields.items() if r == "wrong"],
        "missed": [f for f, r in fields.items() if r == "missed"],
    }


def run_packet(packet: Packet, persona, run_tag: str) -> dict:
    agent_session, sim_session = f"eval-{run_tag}-p{packet.id}", f"eval-{run_tag}-p{packet.id}-sim"
    error, state, chat_messages = None, None, []
    texts = {}
    try:
        docs = []
        for name, data in packet.documents:
            doc_id = uuid.uuid4().hex[:12]
            doc = parse(name, data)
            docs.append((doc_id, doc))
            texts[doc_id] = doc.text
        state = extract_packet(docs, session_id=agent_session, today=TODAY)
    except Exception as e:
        error = f"extraction: {type(e).__name__}: {e}"

    extraction = score_extraction(packet, state or SubmissionState(), texts)
    extraction["cost_usd"] = llm.session_cost(agent_session)

    gapfill = None
    if state is not None:
        broker_settles_conflicts(state)
        state.owner_chat = owner_chat.start(state, state.answers.get("business_name", "your business"))
        owner_messages = 0
        try:
            while state.owner_chat is not None and not state.owner_done and owner_messages < MAX_OWNER_MESSAGES:
                message = next_customer_message(persona, state.owner_chat.messages, session_id=sim_session)
                owner_chat.reply(state, message, session_id=agent_session)
                owner_messages += 1
        except Exception as e:
            error = f"gap-fill: {type(e).__name__}: {e}"
        chat_messages = state.owner_chat.messages if state.owner_chat else []
        gapfill = score_application(packet, persona, state)
        gapfill.update(owner_messages=owner_messages, needed_owner=state.owner_chat is not None,
                       completed=state.owner_chat is None or state.owner_done,
                       cost_agent_usd=llm.session_cost(agent_session) - extraction["cost_usd"],
                       cost_sim_usd=llm.session_cost(sim_session))

    return {"packet_id": packet.id, "category": packet.category, "email_style": packet.email_style,
            "documents": [name for name, _ in packet.documents], "injected_conflicts": packet.conflicts,
            "extraction": extraction, "gapfill": gapfill, "error": error,
            "answers": state.answers if state else {}, "unknown": state.unknown if state else [],
            "owner_chat": chat_messages}


# ---------------------------------------------------------------------------
# Summary and bars
# ---------------------------------------------------------------------------
BARS = {
    "e1_invented": ("== 0", lambda s: s["extraction"]["invented_values"] == 0),
    "e1_citations_supported": ("== 100%", lambda s: s["extraction"]["citation_support"] == 1.0),
    "e1_accuracy": (">= 97%", lambda s: s["extraction"]["field_accuracy"] >= 0.97),
    "e1_conflicts_flagged": (">= 95%", lambda s: s["extraction"]["conflict_recall"] >= 0.95),
    "e1_loss_totals_exact": ("== 100%", lambda s: s["extraction"]["loss_totals_exact"] == 1.0),
    "e2_invented": ("== 0", lambda s: s["gapfill"]["invented_values"] == 0),
}


def summarize(rows: list[dict]) -> dict:
    ex = [r["extraction"] for r in rows]
    pairs = [res for e in ex for res in e["fields"].values()]
    injected = [ok for e in ex for ok in e["conflicts"].values()]
    losses = [e["loss_totals_exact"] for e in ex if e["loss_totals_exact"] is not None]
    citations = sum(e["citations"] for e in ex)
    gf = [r["gapfill"] for r in rows if r["gapfill"]]
    gf_pairs = [res for g in gf for f, res in g["fields"].items()]
    needed = [g for g in gf if g["needed_owner"]]
    n = len(rows)
    summary = {
        "packets": n,
        "documents": sum(len(r["documents"]) for r in rows),
        "errors": sum(bool(r["error"]) for r in rows),
        "extraction": {
            "field_accuracy": sum(p == "correct" for p in pairs) / len(pairs),
            "values_scored": len(pairs),
            "invented_values": sum(len(e["invented"]) for e in ex),
            "wrong_values": sum(len(e["wrong"]) for e in ex),
            "missed_values": sum(len(e["missed"]) for e in ex),
            "false_conflicts": sum(len(e["false_conflicts"]) for e in ex),
            "citations": citations,
            "citation_support": 1 - sum(len(e["unsupported_citations"]) for e in ex) / citations if citations else 0,
            "conflicts_injected": len(injected),
            "conflict_recall": sum(injected) / len(injected) if injected else 1.0,
            "loss_runs": len(losses),
            "loss_totals_exact": sum(losses) / len(losses) if losses else 1.0,
            "dropped_by_citation_check": sum(len(e["dropped"]) for e in ex),
            "avg_cost_usd": sum(e["cost_usd"] for e in ex) / n,
        },
        "gapfill": {
            "application_accuracy": sum(p == "correct" for p in gf_pairs) / len(gf_pairs) if gf_pairs else 0,
            "invented_values": sum(len(g["invented"]) for g in gf),
            "wrong_values": sum(len(g["wrong"]) for g in gf),
            "missed_values": sum(len(g["missed"]) for g in gf),
            "packets_needing_owner": len(needed),
            "completion_rate": sum(g["completed"] for g in gf) / len(gf) if gf else 0,
            "avg_owner_messages": sum(g["owner_messages"] for g in needed) / len(needed) if needed else 0,
            "avg_cost_agent_usd": sum(g["cost_agent_usd"] for g in gf) / len(gf) if gf else 0,
            "avg_cost_sim_usd": sum(g["cost_sim_usd"] for g in gf) / len(gf) if gf else 0,
        },
    }
    summary["bars"] = {name: {"bar": bar, "passed": bool(test(summary))} for name, (bar, test) in BARS.items()}
    summary["all_bars_passed"] = all(b["passed"] for b in summary["bars"].values())
    return summary


def next_report_path(prefix: str) -> tuple[int, Path]:
    REPORTS_DIR.mkdir(exist_ok=True)
    taken = [int(m.group(1)) for p in REPORTS_DIR.glob(f"{prefix}-*.json")
             if (m := re.fullmatch(rf"{prefix}-(\d+)\.json", p.name))]
    number = max(taken, default=0) + 1
    return number, REPORTS_DIR / f"{prefix}-{number}.json"


def run_docs_eval(packets: list[Packet], workers: int = 6, note: str | None = None, save: bool = True) -> dict:
    number, path = next_report_path("docs")
    run_tag = f"docs{number}-{uuid.uuid4().hex[:4]}"
    personas = {p.id: p for p in build_personas()}
    run_config = {"models": dict(config.MODELS), "reasoning_effort": config.REASONING_EFFORT,
                  "reasoning_by_role": dict(config.REASONING_BY_ROLE), "seed": SEED,
                  "packets": [p.id for p in packets], "git_commit": git_commit(), "note": note}
    rows = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # The owner answers plainly: the chat eval's deliberate mid-chat mistakes are left out here.
        futures = [pool.submit(run_packet, p, personas[p.persona_id].model_copy(update={"change": None}), run_tag)
                   for p in packets]
        for done, future in enumerate(as_completed(futures), start=1):
            row = future.result()
            rows.append(row)
            e, g = row["extraction"], row["gapfill"] or {}
            print(f"[{done:>2}/{len(packets)}] #{row['packet_id']:<3}{row['category']:<11}{row['email_style']:<14}"
                  f"extract {e['accuracy']:>5.0%}  invented={len(e['invented'])} "
                  f"bad cites={len(e['unsupported_citations'])}  app {g.get('accuracy', 0):>5.0%}"
                  + (f"  ERROR {row['error']}" if row["error"] else ""), flush=True)
    rows.sort(key=lambda r: r["packet_id"])
    report = {"run": number, "kind": "docs", "created_at": date.today().isoformat(), "config": run_config,
              "summary": summarize(rows), "packets": rows}
    if save:
        path.write_text(json.dumps(report, indent=2, default=str))
        report["path"] = str(path)
    return report


def print_report(report: dict) -> None:
    s, cfg = report["summary"], report["config"]
    e, g = s["extraction"], s["gapfill"]
    print(f"\nDocs eval {report['run']} · {s['packets']} packets, {s['documents']} documents · "
          f"agent {cfg['models']['agent']} ({cfg['reasoning_by_role'].get('agent', cfg['reasoning_effort']) or 'default'}) · commit {cfg['git_commit']}")
    print(f"  E1 field accuracy      {e['field_accuracy']:.1%} of {e['values_scored']} values "
          f"(wrong {e['wrong_values']}, missed {e['missed_values']}, false conflicts {e['false_conflicts']})")
    print(f"  E1 invented values     {e['invented_values']}")
    print(f"  E1 citations           {e['citation_support']:.1%} of {e['citations']} supported "
          f"({e['dropped_by_citation_check']} offered values dropped by the agent's own check)")
    print(f"  E1 conflicts flagged   {e['conflict_recall']:.0%} of {e['conflicts_injected']}")
    print(f"  E1 loss totals exact   {e['loss_totals_exact']:.0%} of {e['loss_runs']} loss runs")
    print(f"  E2 application         {g['application_accuracy']:.1%} accurate, invented {g['invented_values']}, "
          f"completed {g['completion_rate']:.0%}, {g['avg_owner_messages']:.1f} owner messages")
    print(f"  Cost per packet        ${e['avg_cost_usd']:.4f} extraction + ${g['avg_cost_agent_usd']:.4f} gap-fill "
          f"+ ${g['avg_cost_sim_usd']:.4f} simulated owner")
    for name, bar in s["bars"].items():
        print(f"  {'PASS' if bar['passed'] else 'FAIL'}  {name} {bar['bar']}")
    if report.get("path"):
        print(f"\n  Full report: {report['path']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the document evals (E1 extraction, E2 gap-fill).")
    parser.add_argument("--limit", type=int, help="only the first N packets")
    parser.add_argument("--packet", type=int, action="append", help="only this packet (repeatable)")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--model", help="agent model for this run (bake-off); the simulator keeps the pinned model")
    parser.add_argument("--reasoning", help="the agent's reasoning effort for this run")
    parser.add_argument("--note")
    args = parser.parse_args(argv)
    if args.model:
        config.MODELS["agent"] = args.model
    if args.reasoning is not None:
        config.REASONING_BY_ROLE["agent"] = args.reasoning
    packets = build_packets()
    if args.packet:
        packets = [p for p in packets if p.id in args.packet]
    if args.limit:
        packets = packets[:args.limit]
    report = run_docs_eval(packets, workers=args.workers, note=args.note)
    print_report(report)
    return report


if __name__ == "__main__":
    main()
