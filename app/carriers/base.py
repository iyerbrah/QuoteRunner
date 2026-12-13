"""
What every fictional carrier is made of.

A carrier has three sides, kept apart on purpose:
  - its portal: login, then 2-3 pages of fields, then a confirm page   (what the agent sees)
  - its published appetite guide: plain rules any broker can read      (what the matcher reads)
  - its private underwriting rules: decide()                           (what actually happens)

The private rules are always at least as strict as the published guide,
as with real carriers: a broker who follows the guide never loses a quote
by skipping a carrier, but a carrier the guide allows may still decline.
"""

import re
from typing import Any, Callable, Literal, Optional

from pydantic import BaseModel

from app.agent.schema import US_STATES

STATE_CODES = list(US_STATES)
FieldType = Literal["text", "number", "money", "date", "select", "yes_no", "checkbox"]


class PortalField(BaseModel):
    name: str
    label: str
    type: FieldType = "text"
    options: list[str] = []
    required: bool = False
    hint: str = ""
    page: int = 1
    # Shown (and then required, if required) only when another field on the form has one of these values.
    show_if: Optional[tuple[str, list[str]]] = None
    pattern: Optional[str] = None      # a format the portal enforces, in the browser and on the server
    pattern_error: str = ""


class Decision(BaseModel):
    status: Literal["quoted", "declined"]
    premium: Optional[int] = None
    reason: str = ""
    limit_per_occurrence: Optional[int] = None
    limit_aggregate: Optional[int] = None
    deductible: Optional[int] = None
    exclusions: list[str] = []
    notes: list[str] = []              # e.g. "Limits capped at $1,000,000 / $2,000,000"
    # A decline that says what would change it, e.g. {"field": "deductible", "min": 2500}.
    condition: Optional[dict] = None


class AppetiteRule(BaseModel):
    """One line of a published appetite guide, written against the application's facts."""

    text: str                          # as the carrier publishes it
    field: str                         # the application fact it is about
    op: Literal["in", "not_in", "<=", ">=", "is"]
    value: Any
    when: dict[str, list] = {}         # applies only to businesses with these facts
    unsure_values: list = []           # values the rule can't judge (e.g. "other" for a BOP class)


class Page(BaseModel):
    number: int
    title: str


class Carrier(BaseModel):
    slug: str
    name: str
    kind: str                          # one line on the portal page
    color: str                         # portal accent colour
    prefix: str                        # quote reference prefix
    pages: list[Page]
    fields: list[PortalField]
    appetite: list[AppetiteRule]
    appetite_summary: str
    # Portal behaviour the submission agent has to cope with (see app/routes/portals.py).
    hazards: dict[str, Any] = {}
    decide_fn: Callable[[dict], Decision]

    model_config = {"arbitrary_types_allowed": True}

    def decide(self, data: dict) -> Decision:
        return self.decide_fn(data)

    def page_fields(self, number: int) -> list[PortalField]:
        return [f for f in self.fields if f.page == number]


# ---------------------------------------------------------------------------
# Shared helpers for the carriers' forms and rules
# ---------------------------------------------------------------------------
def yes_no(name, label, **kw) -> PortalField:
    return PortalField(name=name, label=label, type="yes_no", options=["yes", "no"], **kw)


DATE_US = r"^(0[1-9]|1[0-2])/(0[1-9]|[12]\d|3[01])/\d{4}$"
FEIN = r"^\d{2}-\d{7}$"
STATE_CODE = r"^[A-Z]{2}$"
STATE_FACTORS = {"CA": 1.25, "NY": 1.3, "FL": 1.15, "TX": 1.1, "NJ": 1.15, "IL": 1.05}


def limit_factor(per_occurrence: int) -> float:
    return {500_000: 0.85, 1_000_000: 1.0, 2_000_000: 1.35}.get(per_occurrence, 1.0 + per_occurrence / 4_000_000)


def deductible_factor(deductible: int) -> float:
    for floor, factor in ((5000, 0.88), (2500, 0.93), (1000, 1.0)):
        if deductible >= floor:
            return factor
    return 1.05


def premium(revenue: int, rate_per_1000: float, factors: float, per_employee: int, employees: int,
            minimum: int) -> int:
    """premium = revenue/1000 x rate x factors + per-employee charge, never below the minimum."""
    raw = revenue / 1000 * rate_per_1000 * factors + per_employee * employees
    return max(minimum, round(raw / 10) * 10)


def capped(requested_occ: int, requested_agg: int, max_occ: int, max_agg: int) -> tuple[int, int, list[str]]:
    occ, agg = min(requested_occ, max_occ), min(requested_agg, max_agg)
    notes = [f"Limits capped at ${occ:,} / ${agg:,} (requested ${requested_occ:,} / ${requested_agg:,})"] \
        if (occ, agg) != (requested_occ, requested_agg) else []
    return occ, agg, notes


def to_int(raw: str) -> int:
    """A whole number as a person might type it: "1,250,000", "$2,500"."""
    cleaned = raw.replace(",", "").replace("$", "").strip()
    if not re.fullmatch(r"\d+", cleaned):
        raise ValueError
    return int(cleaned)
