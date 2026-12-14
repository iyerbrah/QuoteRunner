"""
Field mapping for carrier portals: the part of the submission agent that decides
WHAT goes in each box. (app/agent/submit_browser.py drives the browser.)

For each page of a carrier's portal:
  1. read the page's fields from its HTML                       code
  2. map portal fields to application fields                    LLM, once per page, cached
     (names, labels and types only: the model never sees a value)
  3. fill every value from the application with a fixed transform code
     a required field we don't have -> "needs info", nothing sent

Because the model only says "their gross_sales_thousands is our
annual_revenue_usd, in thousands", it cannot invent a value: every value a
carrier receives comes from the approved application through code.
"""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from html.parser import HTMLParser
from typing import Literal, Optional

from pydantic import BaseModel, ValidationError
from sqlmodel import Session

from app import llm
from app.agent.intake import belongs_to_business, find_question, label
from app.agent.questions import ACORD_QUESTIONS, INDUSTRY_QUESTIONS, MONEY_FIELDS, PRIORITY, industry_categories
from app.agent.schema import BASE_FIELD_GROUP
from app.carriers import CARRIERS, PortalField
from app.db import PortalMapping, get_engine

Transform = Literal["as_is", "thousands", "yes_no", "choice", "date"]


class FieldMap(BaseModel):
    portal_field: str
    source: Optional[str] = None       # our field, or None when we don't hold that fact
    transform: Transform = "as_is"
    option_map: dict[str, str] = {}    # for "choice": our value -> the portal's option


class QuoteResult(BaseModel):
    carrier: str
    carrier_name: str
    status: Literal["quoted", "declined", "needs_info", "not_offered", "skipped", "error"]
    premium: Optional[int] = None
    reference: str = ""
    reason: str = ""
    limit_per_occurrence: Optional[int] = None
    limit_aggregate: Optional[int] = None
    deductible: Optional[int] = None
    exclusions: list[str] = []
    notes: list[str] = []
    expires_on: str = ""               # MM/DD/YYYY, as the carrier shows it
    condition: str = ""                # what a decline said would change it
    retried: str = ""                  # e.g. "Resubmitted with a $2,500 deductible (approved up to $5,000)"
    missing: list[str] = []            # what the carrier needs that we don't have (labels)
    missing_fields: list[str] = []     # the same, as application field names
    sent: dict[str, str] = {}          # exactly what was submitted, field by field
    sources: dict[str, str] = {}       # which application field each value came from
    recovered: list[str] = []          # portal problems the agent got past ("logged in again")
    seconds: float = 0.0


# ---------------------------------------------------------------------------
# 1. Read a portal page's form (plain HTML, like any website)
# ---------------------------------------------------------------------------
class _FormReader(HTMLParser):
    def __init__(self):
        super().__init__()
        self.fields, self.labels, self.hints = [], {}, {}
        self._label_for = self._hint_id = self._select = None
        self._text, self._show_if, self._depth, self._row_depth = [], None, 0, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "div":
            self._depth += 1
            if a.get("data-show-field"):
                # A row the page shows only for some answers (its own script decides).
                self._show_if, self._row_depth = (a["data-show-field"], json.loads(a["data-show-values"])), self._depth
        if tag == "label":
            self._label_for, self._text = a.get("for"), []
        elif tag == "small" and a.get("id"):
            self._hint_id, self._text = a["id"], []
        elif tag in ("input", "select") and a.get("name") and a.get("type") != "hidden":
            kind = a.get("type", "text") if tag == "input" else "select"
            if kind == "text" and "MM/DD/YYYY" in (a.get("placeholder") or ""):
                kind = "date"
            field = {"id": a.get("id"), "name": a["name"], "type": kind, "required": "required" in a,
                     "hint_id": a.get("aria-describedby"), "options": [], "pattern": a.get("data-pattern"),
                     "placeholder": a.get("placeholder") or "", "show_if": self._show_if}
            self.fields.append(field)
            if tag == "select":
                self._select = field
        elif tag == "option" and self._select is not None and a.get("value"):
            self._select["options"].append(a["value"])

    def handle_endtag(self, tag):
        if tag == "div":
            if self._row_depth == self._depth:
                self._show_if = self._row_depth = None
            self._depth -= 1
        if tag == "label" and self._label_for:
            self.labels[self._label_for] = " ".join("".join(self._text).split()).rstrip(" *")
            self._label_for = None
        elif tag == "small" and self._hint_id:
            self.hints[self._hint_id] = " ".join("".join(self._text).split())
            self._hint_id = None
        elif tag == "select":
            self._select = None

    def handle_data(self, data):
        if self._label_for or self._hint_id:
            self._text.append(data)


def read_form(html: str) -> list[PortalField]:
    """The fields of one portal page, as the page itself describes them."""
    reader = _FormReader()
    reader.feed(html)
    out = []
    for f in reader.fields:
        kind = f["type"] if f["type"] in ("number", "select", "date", "checkbox") else "text"
        if kind == "select" and set(f["options"]) == {"yes", "no"}:
            kind = "yes_no"
        hint = reader.hints.get(f["hint_id"], "") or f["placeholder"]
        out.append(PortalField(name=f["name"], label=reader.labels.get(f["id"], f["name"]), type=kind,
                               options=f["options"], required=f["required"], hint=hint, pattern=f["pattern"],
                               show_if=f["show_if"]))
    return out


def form_hash(fields: list[PortalField]) -> str:
    return hashlib.sha256(json.dumps([f.model_dump() for f in fields], sort_keys=True).encode()).hexdigest()


# ---------------------------------------------------------------------------
# 2. Map the portal's fields to ours (LLM, cached)
# ---------------------------------------------------------------------------
def our_fields() -> dict[str, dict]:
    """Every application field the model may map to: label and kind, never a value."""
    fields = {}
    for name in PRIORITY:
        annotation = str(BASE_FIELD_GROUP[name].model_fields[name].annotation)
        kind = "integer" if "int" in annotation else "text"
        if name == "industry_category":
            kind = f"one of {industry_categories()}"
            fields[name] = {"label": label(name), "kind": kind, "values": industry_categories()}
            continue
        elif name == "state":
            kind = "two-letter US state code"
        elif name == "annual_revenue_usd":
            kind = "integer, in US dollars"
        fields[name] = {"label": label(name), "kind": kind}
    for questions in INDUSTRY_QUESTIONS.values():
        for q in questions:
            kind = {"int": "integer", "bool": "yes/no", "choice": f"one of {q.choices}"}.get(q.type, "text")
            fields[q.field] = {"label": q.label, "kind": kind, "values": list(q.choices)}
    for q in ACORD_QUESTIONS.values():
        kind = ("integer, in US dollars" if q.field in MONEY_FIELDS else
                {"int": "integer", "date": "date"}.get(q.type, "text"))
        fields[q.field] = {"label": q.label, "kind": kind}
    return fields


MAP_PROMPT = """You connect an insurance application to a carrier's quote form.
For EACH field of the carrier's form, say which application field holds the same fact,
or null if none does. You never see or write any values.

Transforms:
- "as_is": copy the value unchanged.
- "thousands": the form wants dollars in thousands and our field is in dollars.
- "yes_no": our field is yes/no and the form's options are "yes"/"no".
- "date": our field is a date (the form's date format is handled for you).
- "choice": the form is a dropdown whose options differ from our values. option_map goes
  FROM each of our possible values TO one of THIS form's options, copied exactly:
  {{"<our value>": "<one of the form's options>", ...}}. If none of the form's options fits
  one of our values, leave that value out.
Forms often name the same fact differently ("Headcount" and "Employees", "Named insured"
and "Business name", "Losses" and "Claims"): map those. Mind the units: a form field of type
"number" whose words don't mention dollars holds a count (prior losses = how many claims),
never a dollar amount; dollar amounts go in "money" fields or fields that say dollars.
A form field about a fact we don't collect gets source null.

Application fields:
{ours}"""


def _map_tool(fields: list[PortalField]) -> dict:
    ours = list(our_fields())
    return {"type": "function", "function": {
        "name": "map_fields",
        "description": "Map every carrier form field to an application field.",
        "parameters": {"type": "object", "properties": {"fields": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "portal_field": {"type": "string", "enum": [f.name for f in fields]},
                "source": {"type": ["string", "null"], "enum": ours + [None]},
                "transform": {"type": "string", "enum": ["as_is", "thousands", "yes_no", "choice", "date"]},
                "option_map": {"type": "object", "additionalProperties": {"type": "string"},
                               "description": "keys: OUR values; values: the form's options"},
            },
            "required": ["portal_field", "source", "transform"]}}},
            "required": ["fields"]}}}


def ask_for_mapping(fields: list[PortalField], session_id: Optional[str], note: str = "") -> list[FieldMap]:
    """LLM call: one tool call that maps the whole form (or, with a note, just some fields)."""
    ours = "\n".join(f"- {name}: {f['label']} ({f['kind']})" for name, f in our_fields().items())
    form = json.dumps([f.model_dump() for f in fields], indent=1)
    message = llm.chat([{"role": "system", "content": MAP_PROMPT.format(ours=ours)},
                        {"role": "user", "content": f"Carrier form fields:\n{form}{note}"}],
                       tools=[_map_tool(fields)],
                       tool_choice={"type": "function", "function": {"name": "map_fields"}},
                       model_role="agent", session_id=session_id, purpose="map_fields")
    try:
        raw = json.loads(message.tool_calls[0].function.arguments)["fields"]
    except (TypeError, IndexError, AttributeError, KeyError, json.JSONDecodeError):
        return []
    maps = []
    for item in raw:
        try:
            maps.append(FieldMap.model_validate(item))
        except ValidationError:
            continue
    return maps


def check_mapping(maps: list[FieldMap], fields: list[PortalField]) -> dict[str, FieldMap]:
    """Keep only mappings code can trust: real fields on both sides, a transform that fits."""
    by_name, ours, kept = {f.name: f for f in fields}, our_fields(), {}
    for m in maps:
        field = by_name.get(m.portal_field)
        if field is None or (m.source is not None and m.source not in ours):
            continue
        if m.source is not None:
            kind = ours[m.source]["kind"]
            # Dollars and counts don't mix: a plain number box ("Prior losses (3 years)") takes a
            # count unless its own words say dollars, and a money box never takes a count.
            words = f"{field.name} {field.label} {field.hint}".lower()
            in_dollars = "US dollars" in kind
            if in_dollars and field.type == "number" and not any(w in words for w in ("$", "dollar", "usd", "thousand")):
                continue
            if not in_dollars and kind.startswith("integer") and field.type == "money":
                continue
            if "US dollars" in kind and m.transform in ("as_is", "thousands"):
                # Units come from the form's own words, not the model: a form that says
                # "thousand" gets dollars / 1000, any other form gets dollars as they are.
                says_thousands = "thousand" in f"{field.name} {field.label} {field.hint}".lower()
                m.transform = "thousands" if says_thousands else "as_is"
            if kind == "date":
                m.transform = "date"        # the format comes from the form, in apply_transform
            elif m.transform == "date":
                continue
            if m.transform == "thousands" and not kind.startswith("integer"):
                continue
            if m.transform == "yes_no" and (kind != "yes/no" or set(field.options) != {"yes", "no"}):
                continue
            if m.transform == "choice":
                if field.type != "select":
                    continue
                m.option_map = _orient(m.option_map, ours[m.source].get("values", []), field.options)
                if m.source == "industry_category" and "other" in m.option_map:
                    # "other" only says the business isn't one we ask follow-ups for: it may go to a
                    # catch-all option, never to a specific class ("Service business") nobody stated.
                    option = m.option_map["other"].lower()
                    if "other" not in option and "general" not in option:
                        del m.option_map["other"]
                if not m.option_map:
                    continue
        kept[m.portal_field] = m
    return kept


def _orient(option_map: dict, our_values: list, options: list) -> dict:
    """A dropdown map must go from our values to the form's options. The model sometimes
    writes it backwards; flip it only when that's unambiguous, otherwise drop it."""
    def keep_valid(m):
        return {k: v for k, v in m.items() if k in our_values and v in options}
    forward = keep_valid(option_map)
    # Backwards (option -> our value): keep each of our values that exactly one option points to.
    pointing = {}
    for option, ours in option_map.items():
        pointing.setdefault(ours, []).append(option)
    flipped = keep_valid({ours: opts[0] for ours, opts in pointing.items() if len(opts) == 1})
    return forward if len(forward) >= len(flipped) else flipped


MAPPING_SAMPLES = 3  # independent mapping calls; a field is kept only if most of them agree


def consensus(samples: list[dict[str, FieldMap]]) -> dict[str, FieldMap]:
    """Keep what a majority of independent mappings agree on, nothing else.
    A dropdown keeps only the our-value -> option pairs most samples agree on. Anything
    they disagree on is left out, so it becomes "not offered" or "needs info", not a guess."""
    need = len(samples) // 2 + 1
    agreed = {}
    for name in {n for s in samples for n in s}:
        votes = {}
        for s in samples:
            if name in s:
                key = (s[name].source, s[name].transform)
                votes.setdefault(key, []).append(s[name])
        (source, transform), maps = max(votes.items(), key=lambda kv: len(kv[1]))
        if len(maps) < need:
            continue
        option_map = {}
        if transform == "choice":
            pairs = [pair for m in maps for pair in m.option_map.items()]
            option_map = {ours: opt for ours, opt in set(pairs) if pairs.count((ours, opt)) >= need}
            if not option_map:
                continue
        agreed[name] = FieldMap(portal_field=name, source=source, transform=transform, option_map=option_map)
    return agreed


def learn_mapping(fields: list[PortalField], session_id: Optional[str], note: str = "") -> dict[str, FieldMap]:
    """Ask MAPPING_SAMPLES times in parallel, check each in code, keep what most agree on."""
    with ThreadPoolExecutor(max_workers=MAPPING_SAMPLES) as pool:
        samples = list(pool.map(lambda _: check_mapping(ask_for_mapping(fields, session_id, note), fields),
                                range(MAPPING_SAMPLES)))
    return consensus(samples)


def get_mapping(carrier: str, fields: list[PortalField], session_id: Optional[str] = None) -> dict[str, FieldMap]:
    """The mapping for this exact form: from the cache, or learned once (a few LLM calls)."""
    key = form_hash(fields)
    with Session(get_engine()) as db:
        cached = db.get(PortalMapping, key)
        if cached:
            return {k: FieldMap.model_validate(v) for k, v in json.loads(cached.mapping_json).items()}
    mapping = learn_mapping(fields, session_id)
    # Repair once: required fields left unmapped get a second, focused look.
    unmapped = [f for f in fields if f.required and not (mapping.get(f.name) and mapping[f.name].source)]
    if unmapped:
        note = ("\n\nThese REQUIRED fields were left unmapped: " + ", ".join(f.name for f in unmapped) +
                ". Map each one if any application field holds that fact; otherwise null.")
        retry = learn_mapping(unmapped, session_id, note)
        mapping.update({k: v for k, v in retry.items() if v.source})
    if mapping:
        with Session(get_engine()) as db:
            db.merge(PortalMapping(form_hash=key, carrier=carrier,
                                   mapping_json=json.dumps({k: v.model_dump() for k, v in mapping.items()})))
            db.commit()
    return mapping


# ---------------------------------------------------------------------------
# 3. Fill the form from the application (code only)
# ---------------------------------------------------------------------------
def date_format(field: PortalField) -> str:
    """The date format a form wants, from the form's own words: a native date picker takes
    YYYY-MM-DD; a text box that says MM/DD/YYYY (or checks for slashes) gets that."""
    words = f"{field.hint} {field.pattern or ''}"
    if field.type == "date" and not field.pattern and "MM/DD" not in words:
        return "%Y-%m-%d"
    return "%m/%d/%Y"


def apply_transform(m: FieldMap, value, field: PortalField) -> Optional[str]:
    """Our validated value -> the portal's format. None means we can't express it."""
    if m.transform == "thousands":
        return str(round(value / 1000))
    if m.transform == "yes_no":
        return "yes" if value else "no"
    if m.transform == "choice":
        return m.option_map.get(str(value))
    if m.transform == "date":
        try:
            return date.fromisoformat(str(value)).strftime(date_format(field))
        except ValueError:
            return None
    text = "yes" if value is True else "no" if value is False else str(value)
    return text if field.type not in ("select", "yes_no") or text in field.options else None


class Payload(BaseModel):
    values: dict[str, str] = {}        # portal field -> exactly what to type or pick
    sources: dict[str, str] = {}       # portal field -> the application field it came from
    missing: list[tuple[Optional[str], str]] = []   # (our field or None, label) a required field needs
    unmatched: list[str] = []          # required dropdowns with no option for our value


def build_payload(mapping: dict[str, FieldMap], fields: list[PortalField], answers: dict,
                  earlier: Optional[dict] = None) -> Payload:
    """Every value comes from the approved application through a fixed transform.
    Fields the page shows only for some answers count only when they're shown, given
    what this page and earlier pages (earlier: portal field -> value sent) hold."""
    out, earlier = Payload(), earlier or {}
    for field in fields:
        if field.type == "checkbox":
            continue        # confirmations are ticked by the agent at the end, never mapped
        if field.show_if and {**earlier, **out.values}.get(field.show_if[0]) not in field.show_if[1]:
            continue
        m = mapping.get(field.name)
        value = answers.get(m.source) if m and m.source else None
        text = apply_transform(m, value, field) if value is not None else None
        if text is not None:
            out.values[field.name], out.sources[field.name] = text, m.source
        elif field.required and value is not None and m.transform == "choice":
            out.unmatched.append(f"“{field.label}” option for {value}")
        elif field.required and value is not None and field.type in ("select", "yes_no"):
            out.unmatched.append(f"“{field.label}” option for {value:,}" if isinstance(value, int)
                                 else f"“{field.label}” option for {value}")
        elif field.required and m and m.source and m.source not in ACORD_QUESTIONS \
                and not belongs_to_business(m.source, answers):
            # The form needs a fact that only applies to another kind of business (a roofing
            # specialist's "Trade" for a restaurant): this carrier doesn't write it.
            out.unmatched.append(f"“{field.label}” that fits a {answers.get('industry_category', 'this')} business")
        elif field.required:
            ours = m.source if m and m.source and find_question(m.source) else None
            out.missing.append((ours, label(ours) if ours else field.label))
    return out
