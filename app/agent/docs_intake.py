"""
The document intake agent: a submission packet in, a cited application out.

For each document, in parallel:
  1. one forced tool call, record_facts_with_sources                  LLM
     every fact comes with a quote copied from the document,
     and every loss-run row with the quote of that row
  2. validate the value (Pydantic / the field's question)               code
  3. find the quote in the document and read the value back out of it   code (citations.py)
     anything that fails is dropped, and the broker sees what and why

Then, across documents (all code):
  4. the same value from several documents -> one answer with several sources
     different values -> a conflict for the broker, never a silent pick
  5. claims in the last 3 years, losses incurred and open claims are
     computed from the loss-run rows; the model never adds anything up
"""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any, Optional

from pydantic import BaseModel, ValidationError

from app import llm, tracing
from app.agent import citations
from app.agent.documents import KIND_LABELS, ParsedDocument
from app.agent.intake import find_question, label, validate_field
from app.agent.questions import (ACORD_QUESTIONS, COMPUTED_FIELDS, INDUSTRY_QUESTIONS, PRIORITY,
                                 industry_categories, validate_answer)
from app.agent.schema import BASE_FIELD_GROUP
from app.agent.workflow import Candidate, Claim, Dropped, Source, SubmissionState, set_answer

DOC_FIELDS = PRIORITY + [q.field for qs in INDUSTRY_QUESTIONS.values() for q in qs] + \
    [f for f in ACORD_QUESTIONS if f not in COMPUTED_FIELDS]

EXTRACT_PROMPT = """You read ONE document from a US commercial insurance submission packet
(a {kind}) and record the facts it states, each with an exact quote.

Rules:
- Record only facts this document states. Never infer, calculate, guess or fill in
  typical values. If the document doesn't say it, leave it out.
- quote: copy the exact words from the document that state the value: a short phrase
  or one line. Copy the characters exactly as written; don't paraphrase or join lines.
- value, in the field's format: whole numbers for counts and dollar amounts
  ("$1.2M" -> 1200000, "twelve" -> 12), YYYY-MM-DD for dates, two-letter codes for
  states, true or false for yes/no facts.
- effective_date: the date the new policy should start, as the document states it
  ("effective 1/1/2027", "renews on March 3, 2027", "eff 02/01/2027"). A renewal date
  IS the effective date: "renews on December 24, 2026" -> 2026-12-24, whatever its year,
  even though the current policy ends that day. Always record it when a letter or email
  states it. Only a declarations page's printed policy period ("Policy period: A to B")
  is not an effective date.
- A prior policy's declarations page: record the named insured (business_name), mailing
  address, FEIN, the carrier (prior_carrier), policy number (expiring_policy_number),
  premium (expiring_premium), limits, deductible, and any rating figures it shows
  (employees, revenue, vehicles) exactly as printed.
- A loss run: put every claim row in claims, with its date of loss, a short description,
  total incurred in dollars, open or closed, and the quote of that row. Never add rows
  up or record totals. If it says there were no losses, record prior_claims_3yr = 0 with
  that sentence as the quote. Otherwise don't record prior_claims_3yr from a loss run.
- industry_category: the closest category for the business, quoting the words that
  describe what it does (its operations), never just its name; "other" if none fits.

Fields you may record:
{fields}"""


class Fact(BaseModel):
    field: str
    value: Any = None
    quote: str = ""


class ClaimRow(BaseModel):
    date_of_loss: str
    description: str = ""
    incurred_usd: Any = None
    status: str = "closed"
    quote: str = ""


class DocExtraction(BaseModel):
    facts: list[Fact] = []
    claims: list[ClaimRow] = []
    unreadable: bool = False     # set in code when the model's output couldn't be read at all


def field_list() -> str:
    lines = []
    for field in DOC_FIELDS:
        q = find_question(field)
        kind = {"int": "whole number", "bool": "true/false", "date": "YYYY-MM-DD",
                "choice": f"one of {q.choices}" if q else ""}.get(q.type if q else "text", "text")
        if field in BASE_FIELD_GROUP and "int" in str(BASE_FIELD_GROUP[field].model_fields[field].annotation):
            kind = "whole number"
        if field == "industry_category":
            kind = f"one of {industry_categories()}"
        elif field == "state":
            kind = "two-letter US state code"
        lines.append(f"- {field}: {label(field)} ({kind})")
    return "\n".join(lines)


def extraction_tool() -> dict:
    return {"type": "function", "function": {
        "name": "record_facts_with_sources",
        "description": "Record every fact this document states, each with an exact quote from it.",
        "parameters": {"type": "object", "properties": {
            "facts": {"type": "array", "items": {"type": "object", "properties": {
                "field": {"type": "string", "enum": DOC_FIELDS},
                "value": {"type": ["string", "number", "boolean"]},
                "quote": {"type": "string", "description": "Exact words copied from the document"},
            }, "required": ["field", "value", "quote"]}},
            "claims": {"type": "array", "description": "Loss-run rows only", "items": {"type": "object", "properties": {
                "date_of_loss": {"type": "string", "description": "YYYY-MM-DD"},
                "description": {"type": "string"},
                "incurred_usd": {"type": "integer", "description": "Total incurred for this claim"},
                "status": {"type": "string", "enum": ["open", "closed"]},
                "quote": {"type": "string", "description": "The row, copied exactly"},
            }, "required": ["date_of_loss", "incurred_usd", "status", "quote"]}},
        }, "required": ["facts", "claims"]}}}


def ask_model(doc: ParsedDocument, session_id: Optional[str]) -> DocExtraction:
    """LLM call: one document -> facts and claim rows, each with a quote."""
    system = EXTRACT_PROMPT.format(kind=KIND_LABELS[doc.kind].lower(), fields=field_list())
    message = llm.chat([{"role": "system", "content": system},
                        {"role": "user", "content": f"Document: {doc.filename}\n\n{doc.text}"}],
                       tools=[extraction_tool()],
                       tool_choice={"type": "function", "function": {"name": "record_facts_with_sources"}},
                       model_role="agent", session_id=session_id, purpose="extract_document")
    try:
        return DocExtraction.model_validate(json.loads(message.tool_calls[0].function.arguments))
    except (TypeError, IndexError, AttributeError, json.JSONDecodeError, ValidationError):
        # Unreadable output: nothing from this document (its facts become gaps), and the broker is told.
        return DocExtraction(unreadable=True)


# ---------------------------------------------------------------------------
# Checking one document's output (code)
# ---------------------------------------------------------------------------
class CheckedDocument(BaseModel):
    facts: list[tuple[str, Any, Source]] = []
    claims: list[Claim] = []
    dropped: list[Dropped] = []
    says_no_losses: bool = False


def validate_any(field: str, value):
    """Validate a value for any field, whatever the business's industry turns out to be."""
    for questions in INDUSTRY_QUESTIONS.values():
        for q in questions:
            if q.field == field:
                return validate_answer(q, value)
    return validate_field(field, value, {})


def source_for(doc_id: str, doc: ParsedDocument, span: tuple[int, int]) -> Source:
    start, end = span
    # Emails have no pages; for PDFs the page helps the broker find it in the original.
    page = doc.page_of(start) if doc.filename.lower().endswith(".pdf") else None
    return Source(kind="document", document_id=doc_id, document_name=doc.filename,
                  document_kind=KIND_LABELS[doc.kind], page=page, start=start, end=end, quote=doc.text[start:end])


def check(doc_id: str, doc: ParsedDocument, extraction: DocExtraction, names=()) -> CheckedDocument:
    """`names`: the business names offered in any of the submission's documents."""
    out = CheckedDocument()
    name = f"{KIND_LABELS[doc.kind]} ({doc.filename})"

    def drop(field, value, quote, reason):
        out.dropped.append(Dropped(field=field, value=value, quote=quote[:300], document_name=name, reason=reason))

    names = list(names) + [str(f.value) for f in extraction.facts if f.field == "business_name" and f.value]
    for fact in extraction.facts:
        if fact.field not in DOC_FIELDS:
            continue
        try:
            value = validate_any(fact.field, fact.value)
        except (ValueError, ValidationError, TypeError):
            drop(fact.field, fact.value, fact.quote, "not a valid value")
            continue
        span = citations.find_quote(doc.text, fact.quote)
        if span is None:
            drop(fact.field, value, fact.quote, "quote not found in the document")
            continue
        quoted = doc.text[span[0]:span[1]]
        if not citations.supports(fact.field, value, quoted, names):
            drop(fact.field, value, quoted, "the quote doesn't state this value")
            continue
        if fact.field == "prior_claims_3yr" and doc.kind == "loss_run":
            if value == 0:
                out.says_no_losses = True
            else:
                continue   # a loss run's count is computed from its rows, not read
        out.facts.append((fact.field, value, source_for(doc_id, doc, span)))

    for row in extraction.claims:
        span = citations.find_quote(doc.text, row.quote)
        if span is None:
            drop("claims", row.incurred_usd, row.quote, "claim row not found in the document")
            continue
        quoted = doc.text[span[0]:span[1]]
        when = citations.parse_date(row.date_of_loss)
        try:
            incurred = int(str(row.incurred_usd).replace(",", "").replace("$", ""))
        except (TypeError, ValueError):
            incurred = None
        if when is None or when not in citations.dates_in(quoted):
            drop("claims", row.date_of_loss, quoted, "claim date not in the quoted row")
            continue
        if incurred is None or incurred not in citations.numbers_in(quoted):
            drop("claims", row.incurred_usd, quoted, "claim amount not in the quoted row")
            continue
        words = quoted.lower()
        # The row's own words decide open or closed; the model's reading only if the row says neither.
        status = "closed" if "closed" in words else "open" if "open" in words else \
            ("open" if row.status == "open" else "closed")
        out.claims.append(Claim(date_of_loss=when, description=row.description[:120], incurred_usd=incurred,
                                status=status, source=source_for(doc_id, doc, span)))
    return out


# ---------------------------------------------------------------------------
# Across documents (code)
# ---------------------------------------------------------------------------
def same_value(a, b) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return citations._norm(a) == citations._norm(b)
    return a == b and type(a) is type(b)


def three_years_before(day: date) -> date:
    try:
        return day.replace(year=day.year - 3)
    except ValueError:   # 29 February
        return day.replace(year=day.year - 3, day=28)


def compute_losses(state: SubmissionState, any_loss_run: bool, as_of: date) -> list[tuple[str, int, Source]]:
    """Claims in the 3 years before the effective date, incurred and open, from the rows."""
    if not any_loss_run or (not state.claims and not state.loss_run_says_no_losses):
        return []
    start = three_years_before(as_of)
    recent = [c for c in state.claims if start <= date.fromisoformat(c.date_of_loss) < as_of]
    note = (f"{len(recent)} of {len(state.claims)} loss-run claims dated {start.isoformat()} to "
            f"{as_of.isoformat()} (the 3 years before the effective date)")
    source = Source(kind="computed", note=note)
    return [("prior_claims_3yr", len(recent), source),
            ("total_incurred_3yr", sum(c.incurred_usd for c in recent), source),
            ("open_claims", sum(c.status == "open" for c in recent), source)]


def merge(state: SubmissionState, checked: list[tuple[ParsedDocument, CheckedDocument]],
          today: Optional[date] = None) -> None:
    """Fold every document's checked facts into the state: agreement, conflicts, computed losses."""
    candidates: dict[str, list[Candidate]] = {}

    def offer(field, value, source):
        for c in candidates.setdefault(field, []):
            if same_value(c.value, value):
                c.sources.append(source)
                return
        candidates[field].append(Candidate(value=value, sources=[source]))

    seen_claims = set()
    for doc, result in checked:
        state.dropped.extend(result.dropped)
        state.loss_run_says_no_losses |= result.says_no_losses
        for field, value, source in result.facts:
            offer(field, value, source)
        for claim in result.claims:
            key = (claim.date_of_loss, claim.incurred_usd)
            if key not in seen_claims:   # the same claim on two loss runs counts once
                seen_claims.add(key)
                state.claims.append(claim)

    # The effective date decides the 3-year window, so settle it first.
    effective = candidates.get("effective_date", [])
    as_of = date.fromisoformat(effective[0].value) if len(effective) == 1 else (today or date.today())
    any_loss_run = any(doc.kind == "loss_run" for doc, _ in checked)
    for field, value, source in compute_losses(state, any_loss_run, as_of):
        offer(field, value, source)

    for field, options in candidates.items():
        if len(options) == 1:
            for source in options[0].sources:
                set_answer(state, field, options[0].value, source)
        else:
            state.conflicts[field] = options
            state.answers.pop(field, None)

    # Another industry's facts (e.g. seats for a roofer) are dropped. A follow-up the document
    # states (e.g. "20% subcontracted") is kept even if its lead-in question wasn't stated.
    if "industry_category" in state.answers:
        applicable = {q.field for q in INDUSTRY_QUESTIONS.get(state.answers["industry_category"], [])}
        for questions in INDUSTRY_QUESTIONS.values():
            for q in questions:
                if q.field in state.answers and q.field not in applicable:
                    state.dropped.append(Dropped(field=q.field, value=state.answers.pop(q.field),
                                                 reason=f"doesn't apply to a {state.answers['industry_category']}"))
                    state.sources.pop(q.field, None)


def extract_packet(documents: list[tuple[str, ParsedDocument]], session_id: Optional[str],
                   state: Optional[SubmissionState] = None, today: Optional[date] = None) -> SubmissionState:
    """Read every document (in parallel), check every citation, merge. Returns the state."""
    state = state or SubmissionState()
    docs = [doc for _, doc in documents]
    with ThreadPoolExecutor(max_workers=max(1, min(4, len(docs)))) as pool:
        extractions = list(pool.map(tracing.run_in_context(lambda d: ask_model(d, session_id)), docs))
    names = {str(f.value) for ext in extractions for f in ext.facts if f.field == "business_name" and f.value}
    checked = [(doc, check(doc_id, doc, ext, sorted(names))) for (doc_id, doc), ext in zip(documents, extractions)]
    merge(state, checked, today=today)
    state.document_errors += [{"document": doc.filename, "message": unreadable_message(doc)}
                              for doc, ext in zip(docs, extractions) if ext.unreadable]
    return state


def unreadable_message(doc: ParsedDocument) -> str:
    """What the broker sees when a document's extraction failed: what happened and what to do."""
    what = "the claims" if doc.kind == "loss_run" else "its values"
    return (f"Couldn't read {doc.filename}. No facts were taken from it; "
            f"upload it again or enter {what} by hand.")
