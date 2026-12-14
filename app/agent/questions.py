"""
What the agent asks, and in what order.

  - PRIORITY + BASE_QUESTIONS: the fields every business is asked about
  - INDUSTRY_QUESTIONS: typed follow-ups per industry. Adding an industry
    means adding one entry here; no other code changes.
  - next_question(): the first question that is still open and applies

Pure data and pure functions: no LLM, no database.
"""

import re
from datetime import date
from typing import Annotated, Callable, Literal, Optional

from pydantic import BaseModel, Field, TypeAdapter


class Question(BaseModel):
    field: str                    # key in the answers dict
    label: str                    # short name, used in the summary
    ask: str                      # what we want to know, in plain words
    type: Literal["int", "bool", "choice", "text", "date"] = "text"
    choices: list[str] = []       # allowed values when type is "choice"
    min: Optional[int] = None     # bounds when type is "int"
    max: Optional[int] = None
    # Ask only when this returns True for the answers so far.
    only_if: Optional[Callable[[dict], bool]] = None

    def json_schema(self) -> dict:
        """How this field is described to the LLM in the extraction tool."""
        if self.type == "int":
            schema = {"type": "integer"}
            if self.min is not None:
                schema["minimum"] = self.min
            if self.max is not None:
                schema["maximum"] = self.max
        elif self.type == "bool":
            schema = {"type": "boolean"}
        elif self.type == "choice":
            schema = {"type": "string", "enum": self.choices}
        elif self.type == "date":
            schema = {"type": "string", "format": "date"}
        else:
            schema = {"type": "string"}
        return {**schema, "description": self.ask}


FEIN_PATTERN = re.compile(r"^\d{2}-\d{7}$")


def validate_answer(question: Question, value):
    """Check one industry or ACORD answer against its question. Raises ValueError if invalid."""
    if question.type == "date":
        if isinstance(value, date):
            return value.isoformat()
        return date.fromisoformat(TypeAdapter(str).validate_python(value).strip()).isoformat()
    if question.type == "int" and isinstance(value, str):
        value = value.replace(",", "").replace("$", "").strip()
    if question.type == "int":
        return TypeAdapter(Annotated[int, Field(ge=question.min, le=question.max)]).validate_python(value)
    if question.type == "bool":
        return TypeAdapter(bool).validate_python(value)
    text = TypeAdapter(str).validate_python(value).strip()
    if question.type == "choice":
        text = text.lower()
        if text not in question.choices:
            raise ValueError(f"{value!r} is not one of {question.choices}")
    elif not text:
        raise ValueError("empty answer")
    if question.field == "fein" and not FEIN_PATTERN.match(text):
        raise ValueError(f"{value!r} is not a FEIN like 12-3456789")
    return text


# ---------------------------------------------------------------------------
# Industry follow-ups
# ---------------------------------------------------------------------------
INDUSTRY_QUESTIONS: dict[str, list[Question]] = {
    "roofing": [
        Question(field="roof_max_height_ft", label="Tallest roof worked on (ft)", type="int", min=0, max=1000,
                 ask="What's the tallest roof height you work on, in feet?"),
        Question(field="roofing_work_type", label="Residential or commercial", type="choice",
                 choices=["residential", "commercial", "both"],
                 ask="Is your work residential, commercial, or both?"),
        Question(field="uses_torch_down", label="Torch-down / hot work", type="bool",
                 ask="Do you do any torch-down or other hot work?"),
        Question(field="uses_subcontractors", label="Uses subcontractors", type="bool",
                 ask="Do you use subcontractors?"),
        Question(field="subcontracted_pct", label="Work subcontracted (%)", type="int", min=0, max=100,
                 ask="Roughly what percent of your work is done by subcontractors?",
                 only_if=lambda a: a.get("uses_subcontractors") is True),
    ],
    "daycare": [
        Question(field="licensed_capacity", label="Licensed capacity (children)", type="int", min=1, max=1000,
                 ask="How many children are you licensed to care for?"),
        Question(field="state_licensed", label="State licensed", type="bool",
                 ask="Is the daycare licensed by the state?"),
        Question(field="transports_children", label="Transports children", type="bool",
                 ask="Do you ever drive children anywhere, like field trips or school pickups?"),
        Question(field="has_pool", label="Pool on premises", type="bool",
                 ask="Is there a swimming pool on the premises?"),
    ],
    "restaurant": [
        Question(field="seating_capacity", label="Seats", type="int", min=0, max=5000,
                 ask="How many seats does the restaurant have?"),
        Question(field="serves_alcohol", label="Serves alcohol", type="bool",
                 ask="Do you serve alcohol?"),
        Question(field="alcohol_sales_pct", label="Alcohol share of sales (%)", type="int", min=0, max=100,
                 ask="What percent of your sales comes from alcohol?",
                 only_if=lambda a: a.get("serves_alcohol") is True),
        Question(field="has_deep_fryers", label="Deep fryers", type="bool",
                 ask="Do you use deep fryers?"),
        # Any delivery counts, own drivers or apps: asking only about "your own drivers"
        # turned "yes, through Swiggy-type apps, not our own drivers" into a No.
        Question(field="offers_delivery", label="Offers delivery", type="bool",
                 ask="Do you offer delivery, with your own drivers or through apps like DoorDash or Uber Eats?"),
    ],
}

# ---------------------------------------------------------------------------
# Details: recorded only when the owner volunteers them, never asked, never
# required. Each belongs to a yes/no answer and is kept only while that is yes.
# A value counts only if the owner's own words contain one of its words, so
# the model can't pick "own drivers" for a plain "yes, we deliver".
# ---------------------------------------------------------------------------
class Detail(BaseModel):
    field: str
    label: str
    parent: str                        # the yes/no field it explains
    describe: str                      # how the extraction tool describes it
    choices: dict[str, list[str]]      # value -> words the owner must have used for it


DETAILS = {d.field: d for d in [
    Detail(field="delivery_method", label="Who delivers", parent="offers_delivery",
           describe="(restaurant only) Who makes the deliveries, only if the customer said so: their own "
                    "drivers, third-party apps (DoorDash, Uber Eats, Grubhub...), or both.",
           choices={"own drivers": ["own driver", "our driver", "our drivers", "my driver", "our staff",
                                    "ourselves", "we drive", "in-house", "in house"],
                    "third-party apps": ["apps", "an app", "the app", "app-based", "doordash", "door dash", "uber", "swiggy", "zomato", "grubhub",
                                         "postmates", "deliveroo", "third party", "third-party", "3rd party"],
                    "both": []}),
]}


def validate_detail(detail: Detail, value, message: str) -> str:
    """A detail's value, checked against the owner's own words. Raises ValueError if it isn't supported."""
    text = TypeAdapter(str).validate_python(value).strip().lower()
    if text not in detail.choices:
        raise ValueError(f"{value!r} is not one of {list(detail.choices)}")
    if UNSURE.search(message):
        raise ValueError("the owner isn't sure")      # "not sure if own drivers or apps": ask, don't pick
    needed = [c for c in detail.choices if c != "both"] if text == "both" else [text]
    for choice in needed:
        if not any(said_plainly(word, message) for word in detail.choices[choice]):
            raise ValueError(f"the owner didn't say {choice!r}")
    return text


UNSURE = re.compile(r"\b(not sure|unsure|don't know|dont know|do not know|no idea|not certain)\b", re.I)


def said_plainly(word: str, message: str) -> bool:
    """The word is in the message and not just after a "not" ("not our own drivers" doesn't say own drivers)."""
    text = message.lower()
    for match in re.finditer(r"\b" + re.escape(word), text):
        before = text[max(0, match.start() - 12):match.start()]
        if not re.search(r"\b(not|no|never)\b|n't", before):
            return True
    return False


def industry_categories() -> list[str]:
    """Every industry we have follow-ups for, plus 'other'."""
    return [*INDUSTRY_QUESTIONS, "other"]


def applicable_industry_questions(answers: dict) -> list[Question]:
    """This business's industry questions whose only_if condition holds."""
    questions = INDUSTRY_QUESTIONS.get(answers.get("industry_category"), [])
    return [q for q in questions if q.only_if is None or q.only_if(answers)]


# ---------------------------------------------------------------------------
# Base questions, asked of every business
# ---------------------------------------------------------------------------
# Industry first: it decides which follow-ups apply. The business name is
# last because the customer usually gives it anyway and it changes nothing.
PRIORITY = [
    "description", "industry_category", "state", "num_employees",
    "annual_revenue_usd", "num_vehicles", "prior_claims_3yr",
    "years_in_business", "business_name",
]

# Base fields are validated by the models in schema.py, so these only
# need a label and the wording.
BASE_QUESTIONS = {q.field: q for q in [
    Question(field="description", label="What the business does", ask="What does your business do?"),
    Question(field="industry_category", label="Industry",
             ask=f"Which best describes your business: {', '.join(INDUSTRY_QUESTIONS)}, or something else?"),
    Question(field="state", label="State", ask="Which US state is the business in?"),
    Question(field="num_employees", label="Employees", ask="How many employees do you have, not counting yourself?"),
    Question(field="annual_revenue_usd", label="Annual revenue", ask="What's your annual revenue?"),
    Question(field="num_vehicles", label="Business vehicles", ask="How many vehicles do you use for the business?"),
    Question(field="prior_claims_3yr", label="Claims in last 3 years",
             ask="How many insurance claims has the business filed in the last 3 years?"),
    Question(field="years_in_business", label="Years in business", ask="How many years have you been in business?"),
    Question(field="business_name", label="Business name", ask="What's the name of the business?"),
]}


# ---------------------------------------------------------------------------
# The rest of ACORD 125: what a broker's application needs beyond the owner chat.
# They come from documents (a prior policy, a loss run) or the broker, so the
# owner chat never asks for them.
# ---------------------------------------------------------------------------
MONEY_FIELDS = {"annual_revenue_usd", "limit_per_occurrence", "limit_aggregate", "deductible",
                "expiring_premium", "total_incurred_3yr"}

ACORD_QUESTIONS = {q.field: q for q in [
    Question(field="mailing_address", label="Mailing address", ask="What's the business's mailing address?"),
    Question(field="fein", label="FEIN", ask="What's the business's federal employer ID (FEIN)?"),
    Question(field="effective_date", label="Requested effective date", type="date",
             ask="When should the new policy start?"),
    Question(field="limit_per_occurrence", label="Limit, each occurrence", type="int", min=100_000,
             max=10_000_000, ask="What limit per occurrence is requested?"),
    Question(field="limit_aggregate", label="Limit, general aggregate", type="int", min=100_000,
             max=20_000_000, ask="What general aggregate limit is requested?"),
    Question(field="deductible", label="Deductible", type="int", min=0, max=100_000,
             ask="What deductible is requested?"),
    Question(field="prior_carrier", label="Prior carrier", ask="Who insures the business today?"),
    Question(field="expiring_premium", label="Expiring premium", type="int", min=0, max=10_000_000,
             ask="What does the current policy cost per year?"),
    Question(field="expiring_policy_number", label="Expiring policy number",
             ask="What's the current policy number?"),
    # Computed in code from the loss-run rows, never read as a total.
    Question(field="total_incurred_3yr", label="Losses incurred, last 3 years", type="int", min=0,
             max=100_000_000, ask="What were total losses incurred in the last 3 years?"),
    Question(field="open_claims", label="Open claims", type="int", min=0, max=1_000,
             ask="How many claims are still open?"),
]}
COMPUTED_FIELDS = {"total_incurred_3yr", "open_claims"}
# What a broker must settle before approving: the coverage asked for and when it starts.
BROKER_REQUIRED = ["effective_date", "limit_per_occurrence", "limit_aggregate", "deductible"]


def next_question(answers: dict, unknown: list[str]) -> Optional[Question]:
    """The first open question that applies, or None when the form is complete."""
    def is_open(field):
        return field not in answers and field not in unknown

    for field in PRIORITY:
        if is_open(field):
            return BASE_QUESTIONS[field]
    for question in applicable_industry_questions(answers):
        if is_open(question.field):
            return question
    return None
