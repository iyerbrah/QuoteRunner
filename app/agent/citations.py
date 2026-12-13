"""
Citations, checked in code. The model reads a document and returns each fact
with a quote copied from it. A fact is kept only if:

  1. the quote really is in the document: find_quote() locates it exactly,
     or after ignoring case, spacing and quote styles, and returns its
     character span; and
  2. code can read the value back out of the quote: supports() parses the
     numbers, dates, states, names or yes/no words in the quote and checks
     the value is among them.

Anything else is dropped (and shown to the broker as dropped), so a value the
model made up, or one it read from somewhere else, can't reach the application.
"""

import re
from datetime import date, datetime
from typing import Optional

from app.agent.schema import US_STATES

# ---------------------------------------------------------------------------
# 1. Is the quote in the document?
# ---------------------------------------------------------------------------
_FOLD = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-"})


def _normalise_with_map(text: str) -> tuple[str, list[int]]:
    """Lowercase, fold quote styles, squeeze whitespace; remember each char's original offset."""
    out, where, prev_space = [], [], False
    for i, ch in enumerate(text.translate(_FOLD)):
        if ch.isspace():
            if prev_space or not out:
                continue
            out.append(" ")
            prev_space = True
        else:
            out.append(ch.lower())
            prev_space = False
        where.append(i)
    return "".join(out), where


def find_quote(document: str, quote: str) -> Optional[tuple[int, int]]:
    """(start, end) of quote in document, or None. Exact match first, then a forgiving one."""
    quote = quote.strip()
    if len(quote) < 2:
        return None
    start = document.find(quote)
    if start >= 0:
        return start, start + len(quote)
    doc_norm, where = _normalise_with_map(document)
    quote_norm, _ = _normalise_with_map(quote.strip(" .…\"'"))
    if len(quote_norm) < 2:
        return None
    at = doc_norm.find(quote_norm)
    if at < 0:
        return None
    return where[at], where[at + len(quote_norm) - 1] + 1


# ---------------------------------------------------------------------------
# 2. Does the quote say this value?
# ---------------------------------------------------------------------------
WORD_NUMBERS = {"zero": 0, "no": 0, "none": 0, "one": 1, "a single": 1, "two": 2, "a couple of": 2,
                "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                "eleven": 11, "twelve": 12, "a dozen": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
                "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20}
_NUMBER = re.compile(r"(?<![\w.])\$?\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*"
                     r"(million|mil|mm|m|thousand|k|bn|billion)?(?![a-z])", re.I)
MULTIPLIERS = {"million": 1_000_000, "mil": 1_000_000, "mm": 1_000_000, "m": 1_000_000,
               "thousand": 1_000, "k": 1_000, "bn": 1_000_000_000, "billion": 1_000_000_000}


def numbers_in(text: str) -> set[int]:
    """Every whole number the text states: "$1.2M", "1,250,000", "45 ft", "30%", "twelve"."""
    found = set()
    for whole, fraction, unit in _NUMBER.findall(text):
        value = float(whole.replace(",", "") + (fraction or ""))
        if unit:
            value *= MULTIPLIERS[unit.lower()]
        if value == int(value) or unit:
            found.add(round(value))
    lowered = f" {text.lower()} "
    for word, value in WORD_NUMBERS.items():
        if re.search(rf"(?<![a-z]){re.escape(word)}(?![a-z])", lowered):
            found.add(value)
    return found


MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}


def dates_in(text: str) -> set[str]:
    """Every date the text states, as YYYY-MM-DD: 01/15/2027, 2027-01-15, January 15, 2027, Jan 15 2027."""
    found = set()

    def add(y, m, d):
        try:
            found.add(date(int(y), int(m), int(d)).isoformat())
        except ValueError:
            pass

    for m, d, y in re.findall(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", text):
        add(y, m, d)
    for y, m, d in re.findall(r"\b(\d{4})-(\d{2})-(\d{2})\b", text):
        add(y, m, d)
    for month, d, y in re.findall(r"\b([A-Za-z]{3,9})\.? (\d{1,2})(?:st|nd|rd|th)?,? (\d{4})\b", text):
        number = next((n for name, n in MONTHS.items() if name.startswith(month.lower())), None)
        if number and len(month) >= 3:
            add(y, number, d)
    return found


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


NEGATIONS = re.compile(r"\b(no|not|none|without|never|n/a|don't|doesn't|does not|do not|isn't|zero|nor)\b", re.I)

# Words a quote must contain to support a yes/no or choice field. The model's
# value says yes or no; these make sure the quote is about the right thing.
KEYWORDS = {
    "uses_torch_down": ["torch", "hot work"],
    "uses_subcontractors": ["subcontract", "sub-contract", "subs "],
    # "Licensed for 6 children" is about capacity, not a state license: the quote must say "state".
    "state_licensed": ["state licens", "licensed by the state", "state-licensed", "state license"],
    "transports_children": ["transport", "field trip", "pick", "drive", "van", "bus"],
    "has_pool": ["pool"],
    "serves_alcohol": ["alcohol", "liquor", "beer", "wine", "bar", "cocktail"],
    "has_deep_fryers": ["fryer", "frying", "fried"],
    "offers_delivery": ["deliver"],
}
INDUSTRY_WORDS = {
    "roofing": ["roof"],
    "daycare": ["daycare", "day care", "child care", "childcare", "preschool", "children", "kids"],
    "restaurant": ["restaurant", "cafe", "café", "diner", "grill", "kitchen", "eatery", "cantina", "pizza",
                   "sushi", "bbq", "barbecue", "taqueria", "bistro", "food"],
}


def _state_in(value: str, quote: str) -> bool:
    if re.search(rf"\b{value}\b", quote):               # "Houston, TX"
        return True
    return US_STATES[value].lower() in quote.lower()     # "Texas"


NAME_LINE = re.compile(r"^\s*(named insured|insured|business name|business|company|applicant|account)\s*:.*$",
                       re.IGNORECASE | re.MULTILINE)


def without_names(quote: str, names=()) -> str:
    """The quote minus what only names the business: "Harbor Roofing" says what it's called, not what it does."""
    text = NAME_LINE.sub(" ", quote)
    for name in names:
        if name:
            text = re.sub(re.escape(str(name)), " ", text, flags=re.IGNORECASE)
    return text


def supports(field: str, value, quote: str, names=()) -> bool:
    """Can code read this value out of the quote? `names` are the business's names in the same
    document: they never count as evidence of what the business does."""
    q = quote.lower()
    if isinstance(value, bool):
        about = any(k in q for k in KEYWORDS.get(field, [])) or not KEYWORDS.get(field)
        negated = bool(NEGATIONS.search(quote)) or re.search(r"[:\s](no|n)\s*$", q.strip()) is not None
        if value is False:
            return about and (negated or bool(re.search(r"\b(no|n|false)\b", q)))
        return about and not negated
    if isinstance(value, int):
        return value in numbers_in(quote)
    value = str(value)
    if field == "state":
        return value in US_STATES and _state_in(value, quote)
    if field == "industry_category":
        if value == "other":
            return True
        q = without_names(quote, names).lower()
        return any(w in q for w in INDUSTRY_WORDS.get(value, []))
    if field == "effective_date":
        return value in dates_in(quote)
    if field == "roofing_work_type":
        if value == "both":
            return ("both" in q) or ("residential" in q and "commercial" in q)
        return value in q
    if field == "description":
        words = _words(value)
        said = set(_words(without_names(quote, names)))
        return bool(words) and 2 * sum(w in said for w in words) >= len(words)
    if field == "fein":
        return re.sub(r"\D", "", value) in re.sub(r"\D", "", quote)
    return _norm(value) in _norm(quote)                 # names, addresses, carriers, policy numbers


def parse_date(text: str) -> Optional[str]:
    """One date from a loss-run cell, as YYYY-MM-DD, or None."""
    found = dates_in(text)
    if len(found) == 1:
        return found.pop()
    try:
        return datetime.fromisoformat(text.strip()).date().isoformat()
    except ValueError:
        return None

