"""
The broker memo: advice on one submission, written by plain Python rules (no LLM).

build_memo(state) looks at the application, the loss run and the carrier quotes and
returns an AdviceMemo:
  - flags           things the broker should look at, each with the fact it rests on
                      coverage: gaps for this kind of business (liquor liability, HNOA, ...)
                      quote:    checks on each quote (expiry, premium vs expiring, deductible, limits)
                      loss:     open claims, claim frequency, a rising trend, one large loss
  - recommendation  which quote to present first, and why
  - exclusion_notes what each exclusion a carrier returned means, in one sentence
  - coverage        rules.recommend_coverage(), surfaced as is
and merges the broker's own edits, stored in state.advice: a note, dismissed flags,
and the sign-off (approved, approved_at).

Every threshold is a named constant here, so a broker can read and argue with it.
"""

import re
from datetime import date, datetime, timedelta
from typing import Literal, Optional

from pydantic import BaseModel, ValidationError, computed_field

from app.agent.intake import format_value, label
from app.agent.rules import coded_risk_flags, recommend_coverage
from app.agent.submit import QuoteResult
from app.agent.workflow import Claim, SubmissionState

PREMIUM_SWING = 0.30          # a quote more than 30% off the expiring premium, either way, gets a flag
LARGE_LOSS_USD = 50_000       # one claim at or above this is a large loss
FREQUENT_CLAIMS = 3           # this many claims in 3 years is high frequency (2 is worth a note)
TREND_FACTOR = 1.25           # latest year's losses above 1.25x the average of the two before: rising

GROUPS = ("coverage", "quote", "loss")
# The application field each rules.py risk flag rests on, for its basis line.
RISK_FIELDS = {"roof_height": "roof_max_height_ft", "hot_work": "uses_torch_down",
               "subcontractor_certificates": "subcontracted_pct", "daycare_pool": "has_pool",
               "bar_exposure": "alcohol_sales_pct"}
SEVERITIES = ("high", "medium", "info")


class Flag(BaseModel):
    code: str                 # stable id, e.g. "liquor_liability", "quote_expires_before_effective"
    group: Literal["coverage", "quote", "loss"]
    severity: Literal["high", "medium", "info"]
    title: str                # one line
    detail: str               # one sentence: why it matters, what to do
    basis: str = ""           # the fact it rests on
    carrier: Optional[str] = None   # quote checks: the carrier slug

    @computed_field
    @property
    def id(self) -> str:
        """What the broker dismisses: the code, plus the carrier for a quote check."""
        return f"{self.code}:{self.carrier}" if self.carrier else self.code


class MemoRecommendation(BaseModel):
    carrier: Optional[str] = None   # None: nothing to recommend yet
    carrier_name: str = ""
    reasons: list[str] = []


class CoverageItem(BaseModel):
    policy: str
    why: str


class AdviceMemo(BaseModel):
    flags: list[Flag] = []
    recommendation: Optional[MemoRecommendation] = None
    exclusion_notes: dict[str, str] = {}
    coverage: list[CoverageItem] = []
    note: str = ""
    dismissed: list[str] = []       # flag ids the broker dismissed
    approved: bool = False
    approved_at: Optional[str] = None

    def active(self) -> list[Flag]:
        """Flags the broker hasn't dismissed."""
        return [f for f in self.flags if f.id not in self.dismissed]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def money(n: int) -> str:
    return f"${n:,}"


def us_date(d: date) -> str:
    return d.strftime("%m/%d/%Y")


def parse_date(text: str) -> Optional[date]:
    """An ISO date (the application) or MM/DD/YYYY (a carrier's quote). None if neither."""
    for fmt in ("%Y-%m-%d", "%m/%d/%Y"):
        try:
            return datetime.strptime((text or "").strip(), fmt).date()
        except ValueError:
            continue
    return None


def cited(state: SubmissionState, field: str, text: str) -> str:
    """'Expiring premium $22,140 (Prior policy p.1)': the fact plus where it came from."""
    sources = state.sources.get(field)
    return f"{text} ({sources[0].short()})" if sources else text


def quotes_of(state: SubmissionState) -> list[QuoteResult]:
    """The carrier results, checked by Pydantic; anything unreadable is skipped."""
    results = []
    for raw in state.quotes:
        try:
            results.append(QuoteResult.model_validate(raw))
        except ValidationError:
            continue
    return results


def quoted(state: SubmissionState) -> list[QuoteResult]:
    return [q for q in quotes_of(state) if q.status == "quoted" and q.premium is not None]


def open_claims(state: SubmissionState) -> list[Claim]:
    return [c for c in state.claims if c.status == "open"]


def claim_words(claim: Claim) -> str:
    """The loss-run row's own words when we have them (its checked quote), else the description."""
    return (claim.source.quote or claim.description).strip()


KITCHEN_FIRE = re.compile(r"\b(grease|kitchen|fryer|hood|cooking|stove|range)\b.{0,20}\bfire\b|"
                          r"\bfire\b.{0,20}\b(grease|kitchen|fryer|hood|cooking|stove|range)\b", re.I)


def is_kitchen_fire(claim: Claim) -> bool:
    """A loss-run row about a cooking fire: "Kitchen grease fire", "fire in the fryer". Reads the row's
    quote and its short description (written from that row)."""
    return bool(KITCHEN_FIRE.search(f"{claim.source.quote}\n{claim.description}"))


# ---------------------------------------------------------------------------
# Coverage gaps, per industry
# ---------------------------------------------------------------------------
def excluded_by(state: SubmissionState, words: str) -> list[str]:
    """Names of quoting carriers whose exclusions mention these words."""
    return [q.carrier_name for q in quoted(state) if any(words in e.lower() for e in q.exclusions)]


def coverage_flags(state: SubmissionState) -> list[Flag]:
    a = state.answers
    flags = []
    category = a.get("industry_category")

    if a.get("serves_alcohol") is True:
        excluders = excluded_by(state, "liquor")
        pct = a.get("alcohol_sales_pct")
        basis = cited(state, "serves_alcohol", "Serves alcohol: Yes")
        if pct is not None:
            basis += f"; alcohol {pct}% of sales"
        if excluders:
            basis += f"; excluded by {', '.join(excluders)}"
        flags.append(Flag(code="liquor_liability", group="coverage", severity="high",
                          title="Serves alcohol, and general liability usually excludes liquor liability.",
                          detail="Quote liquor liability separately before you present the options.",
                          basis=basis))

    if a.get("offers_delivery") is True:
        method = a.get("delivery_method")
        if method == "third-party apps":
            title = "Delivers through third-party apps, not its own drivers."
            detail = "Hired and non-owned auto is still worth a question: the app's cover may not protect the business."
        else:
            title = "Delivers food, and its own auto policy won't cover drivers' cars."
            detail = "Add hired and non-owned auto, or confirm the drivers' own cover."
        basis = cited(state, "offers_delivery", "Offers delivery: Yes")
        if method:
            basis += f"; by {method}"
        flags.append(Flag(code="hired_non_owned_auto", group="coverage", severity="medium",
                          title=title, detail=detail, basis=basis))

    if category == "roofing":
        flags.append(Flag(code="products_completed_ops", group="coverage", severity="medium",
                          title="Roofing claims often come after the job is done.",
                          detail="Check every quote includes products and completed operations without a low "
                                 "sublimit.",
                          basis=cited(state, "industry_category", "Industry: roofing")))

    if category == "daycare":
        excluders = excluded_by(state, "abuse")
        basis = cited(state, "industry_category", "Industry: daycare")
        if excluders:
            basis += f"; excluded or sublimited by {', '.join(excluders)}"
        flags.append(Flag(code="abuse_molestation", group="coverage", severity="high",
                          title="Childcare liability usually excludes abuse and molestation.",
                          detail="Quote abuse and molestation cover separately, with a limit the owner can live with.",
                          basis=basis))

    if category == "restaurant":
        fire_claims = [c for c in state.claims if is_kitchen_fire(c)]
        if a.get("has_deep_fryers") is True or fire_claims:
            facts = [cited(state, "has_deep_fryers", "Deep fryers: Yes")] if a.get("has_deep_fryers") is True else []
            facts += [f"{us_date(date.fromisoformat(c.date_of_loss))} claim: {claim_words(c)} "
                      f"({c.source.short()})" for c in fire_claims]
            flags.append(Flag(code="kitchen_fire_suppression", group="coverage",
                              severity="high" if fire_claims else "medium",
                              title="Cooks with grease, so carriers will ask about the hood fire-suppression system."
                              if not fire_claims else "Has had a kitchen fire, and cooks with grease.",
                              detail="Ask the owner whether the cooking line has an automatic (UL 300) hood "
                                     "suppression system, when it was last serviced, and how often the hood and "
                                     "ducts are cleaned.",
                              basis="; ".join(facts)))

    if a.get("num_employees"):
        why = ("Texas lets most private employers opt out, but going without it is risky."
               if a.get("state") == "TX" else "Most states require it once there are employees.")
        flags.append(Flag(code="workers_comp", group="coverage", severity="medium",
                          title="Has employees, and workers' compensation is a separate policy.",
                          detail=f"{why} Confirm the owner has it, or quote it.",
                          basis=cited(state, "num_employees", f"Employees: {a['num_employees']:,}")))

    if a.get("num_vehicles") or a.get("transports_children") is True:
        basis = (cited(state, "num_vehicles", f"Business vehicles: {a['num_vehicles']}") if a.get("num_vehicles")
                 else cited(state, "transports_children", "Transports children: Yes"))
        flags.append(Flag(code="commercial_auto", group="coverage", severity="medium",
                          title="Uses vehicles for the business.",
                          detail="Personal auto policies usually don't cover business use; confirm commercial auto.",
                          basis=basis))

    # The hard-to-place facts from rules.py. Claim counts are covered by the loss checks below.
    for code, text in coded_risk_flags(a):
        if code == "multiple_claims":
            continue
        title, _, detail = text.partition(": ")
        field = RISK_FIELDS.get(code)
        basis = cited(state, field, f"{label(field)}: {format_value(field, a[field])}") if field in a else ""
        flags.append(Flag(code=code, group="coverage", severity="medium", title=title + ".",
                          detail=detail[:1].upper() + detail[1:], basis=basis))
    return flags


# ---------------------------------------------------------------------------
# Quote checks, per quoted carrier
# ---------------------------------------------------------------------------
def quote_flags(state: SubmissionState) -> list[Flag]:
    a = state.answers
    flags = []
    effective = parse_date(a.get("effective_date") or "")
    expiring = a.get("expiring_premium")
    opens = open_claims(state)
    for q in quoted(state):
        name = q.carrier_name

        expires = parse_date(q.expires_on)
        if expires and effective and expires < effective:
            days = (effective - expires).days
            flags.append(Flag(code="quote_expires_before_effective", group="quote", severity="high",
                              carrier=q.carrier,
                              title=f"{name}: valid until {us_date(expires)}, {days} days before the policy "
                                    f"would start on {us_date(effective)}.",
                              detail="Ask for a later expiry or a new quote.",
                              basis=f"Quote valid until {q.expires_on}; "
                                    + cited(state, "effective_date", f"effective {us_date(effective)}")))

        if expiring:
            change = (q.premium - expiring) / expiring
            basis = f"Quote {money(q.premium)}; " + cited(state, "expiring_premium",
                                                         f"expiring premium {money(expiring)}")
            if change < -PREMIUM_SWING:
                claims = f", with {len(opens)} open claim{'s' if len(opens) != 1 else ''}" if opens else ""
                flags.append(Flag(code="premium_far_below_expiring", group="quote", severity="high",
                                  carrier=q.carrier,
                                  title=f"{name}: premium {money(q.premium)} is {round(-change * 100)}% under "
                                        f"the expiring {money(expiring)}{claims}.",
                                  detail="Check what was left out before you present it.", basis=basis))
            elif change > PREMIUM_SWING:
                flags.append(Flag(code="premium_far_above_expiring", group="quote", severity="medium",
                                  carrier=q.carrier,
                                  title=f"{name}: premium {money(q.premium)} is {round(change * 100)}% over the "
                                        f"expiring {money(expiring)}.",
                                  detail="Be ready to explain the increase, or look for another market.",
                                  basis=basis))

        wanted = a.get("deductible")
        if q.deductible is not None and wanted is not None and q.deductible > wanted:
            flags.append(Flag(code="deductible_above_request", group="quote", severity="medium",
                              carrier=q.carrier,
                              title=f"{name}: deductible {money(q.deductible)}, above the {money(wanted)} "
                                    f"requested.",
                              detail="Make sure the owner agrees to the higher deductible."
                                     + (f" {q.retried}." if q.retried else ""),
                              basis=cited(state, "deductible", f"Requested deductible {money(wanted)}")))

        occ, agg = a.get("limit_per_occurrence"), a.get("limit_aggregate")
        got = (q.limit_per_occurrence, q.limit_aggregate)
        if occ is not None and agg is not None and None not in got and got != (occ, agg):
            lower = got[0] < occ or got[1] < agg
            flags.append(Flag(code="limits_changed", group="quote", severity="high" if lower else "info",
                              carrier=q.carrier,
                              title=f"{name}: limits {money(got[0])} / {money(got[1])}, not the "
                                    f"{money(occ)} / {money(agg)} requested.",
                              detail=("Lower than asked: an umbrella or another market may be needed."
                                      if lower else "Higher than asked; check the premium reflects it."),
                              basis=cited(state, "limit_per_occurrence",
                                          f"Requested {money(occ)} / {money(agg)}")))
    return flags


# ---------------------------------------------------------------------------
# Loss history, from the loss-run rows
# ---------------------------------------------------------------------------
def claim_line(c: Claim) -> str:
    when = parse_date(c.date_of_loss)
    return f"{c.description or 'Claim'} {us_date(when) if when else c.date_of_loss} {money(c.incurred_usd)}"


def loss_flags(state: SubmissionState) -> list[Flag]:
    claims = state.claims
    if not claims:
        return []
    flags = []
    effective = parse_date(state.answers.get("effective_date") or "") or date.today()
    loss_run = claims[0].source.short()

    opens = open_claims(state)
    if opens:
        flags.append(Flag(code="open_claims", group="loss", severity="high" if len(opens) >= 2 else "medium",
                          title=f"{len(opens)} open claim{'s' if len(opens) != 1 else ''} on the loss run.",
                          detail="Open claims can still grow; carriers will ask for status and reserves.",
                          basis="; ".join(claim_line(c) for c in opens) + f" ({loss_run})"))

    def in_year(c: Claim, years_back: int) -> bool:
        """Policy year k before the effective date: [effective - (k+1) years, effective - k years)."""
        when = parse_date(c.date_of_loss)
        return bool(when) and effective - timedelta(days=365 * (years_back + 1)) <= when \
            < effective - timedelta(days=365 * years_back)

    recent = [c for c in claims if any(in_year(c, k) for k in range(3))]
    if len(recent) >= 2:
        flags.append(Flag(code="claim_frequency", group="loss",
                          severity="high" if len(recent) >= FREQUENT_CLAIMS else "medium",
                          title=f"{len(recent)} claims in the 3 years before the policy starts.",
                          detail="Standard markets may decline or surcharge; have a specialty (E&S) market ready.",
                          basis=f"{len(recent)} loss-run rows since {us_date(effective - timedelta(days=365 * 3))}"
                                f" ({loss_run})"))

    by_year = [sum(c.incurred_usd for c in claims if in_year(c, k)) for k in range(3)]
    earlier = (by_year[1] + by_year[2]) / 2
    if by_year[0] and earlier and by_year[0] > TREND_FACTOR * earlier:
        flags.append(Flag(code="loss_trend", group="loss", severity="medium",
                          title="Losses are rising.",
                          detail="The latest year's losses are well above the two before; expect underwriters "
                                 "to ask what changed.",
                          basis=f"Incurred by policy year, newest first: "
                                f"{', '.join(money(n) for n in by_year)} ({loss_run})"))

    largest = max(claims, key=lambda c: c.incurred_usd)
    if largest.incurred_usd >= LARGE_LOSS_USD:
        flags.append(Flag(code="large_loss", group="loss", severity="medium",
                          title=f"One large loss: {money(largest.incurred_usd)}.",
                          detail="Underwriters will want to know what happened and what was fixed since.",
                          basis=f"{claim_line(largest)}, {largest.status} ({loss_run})"))
    return flags


# ---------------------------------------------------------------------------
# What each exclusion means
# ---------------------------------------------------------------------------
EXCLUSION_MEANINGS = {
    "liquor liability": "No cover for harm caused by someone the business served alcohol to; it needs its own "
                        "liquor liability policy.",
    "abuse and molestation": "No cover for claims that a child or client was abused while in the business's care.",
    "assault and battery": "No cover for fights or attacks on the premises, by staff or customers.",
    "exterior insulation and finish systems (eifs)": "No cover for claims from synthetic stucco (EIFS) work, "
                                                     "a common source of water-damage suits.",
    "residential tract housing (more than 25 units)": "No cover for work on housing developments of more than "
                                                      "25 units.",
    "hot work without a fire extinguisher on the roof": "No cover for fires from torch-down work unless a fire "
                                                        "extinguisher was on the roof.",
    "hot work without a written fire-watch program": "No cover for fires from torch-down work unless the business "
                                                     "has a written fire-watch program.",
    "work above 3 stories": "No cover for injury or damage from roof work higher than three stories.",
}
UNKNOWN_EXCLUSION = "Not in our notes yet: read the carrier's wording before you present it."


def explain_exclusion(text: str) -> str:
    key = text.strip().lower()
    if key in EXCLUSION_MEANINGS:
        return EXCLUSION_MEANINGS[key]
    if key.startswith("abuse and molestation (sublimit"):
        sublimit = text[text.find("sublimit") + len("sublimit"):].strip(" )")
        return f"Abuse and molestation claims are covered only up to {sublimit}, not the full limit."
    return UNKNOWN_EXCLUSION


def exclusion_notes(state: SubmissionState) -> dict[str, str]:
    return {e: explain_exclusion(e) for q in quoted(state) for e in q.exclusions}


# ---------------------------------------------------------------------------
# Recommendation
# ---------------------------------------------------------------------------
def recommend(state: SubmissionState, flags: list[Flag]) -> MemoRecommendation:
    """Prefer quotes with no open high check, then the requested limits, then the lowest premium."""
    options = quoted(state)
    if not options:
        results = quotes_of(state)
        if not results:
            return MemoRecommendation(reasons=["No quotes yet."])
        why = "; ".join(f"{q.carrier_name} {q.status.replace('_', ' ')}" for q in results)
        return MemoRecommendation(reasons=[f"No carrier quoted: {why}."])

    a = state.answers
    requested = (a.get("limit_per_occurrence"), a.get("limit_aggregate"))

    def high(q):
        return [f for f in flags if f.carrier == q.carrier and f.severity == "high"]

    def has_limits(q):
        return None in requested or (q.limit_per_occurrence, q.limit_aggregate) == requested

    best = min(options, key=lambda q: (bool(high(q)), not has_limits(q), q.premium))
    reasons = []
    cheapest = min(q.premium for q in options)
    if len(options) == 1:
        reasons.append(f"The only quote: {money(best.premium)}.")
    elif best.premium == cheapest:
        reasons.append(f"Lowest premium of {len(options)} quotes: {money(best.premium)}.")
    else:
        reasons.append(f"{money(best.premium)}, not the cheapest ({money(cheapest)}): the cheaper quotes "
                       f"failed a quote check.")
    if None not in requested:
        reasons.append(f"Requested limits {money(requested[0])} / {money(requested[1])}." if has_limits(best)
                       else f"Limits {money(best.limit_per_occurrence)} / {money(best.limit_aggregate)}, "
                            f"not the requested {money(requested[0])} / {money(requested[1])}.")
    effective = parse_date(a.get("effective_date") or "")
    expires = parse_date(best.expires_on)
    if effective and expires and expires >= effective:
        reasons.append(f"Quote valid past the {us_date(effective)} start.")
    reasons.append(f"Excludes: {'; '.join(best.exclusions)}." if best.exclusions else "No exclusions listed.")
    for f in high(best):
        reasons.append(f"Check first: {f.title}")
    return MemoRecommendation(carrier=best.carrier, carrier_name=best.carrier_name, reasons=reasons)


# ---------------------------------------------------------------------------
# The memo
# ---------------------------------------------------------------------------
def sort_key(f: Flag) -> tuple:
    return GROUPS.index(f.group), SEVERITIES.index(f.severity)


def build_memo(state: SubmissionState) -> AdviceMemo:
    """The advice for this submission, with the broker's stored edits merged in."""
    flags = sorted(coverage_flags(state) + quote_flags(state) + loss_flags(state), key=sort_key)
    edits = state.advice or {}
    ids = {f.id for f in flags}
    dismissed = [i for i in edits.get("dismissed", []) if i in ids]
    live = [f for f in flags if f.id not in dismissed]   # a dismissed check no longer counts against a quote
    return AdviceMemo(flags=flags, recommendation=recommend(state, live), exclusion_notes=exclusion_notes(state),
                      coverage=[CoverageItem(policy=r.policy, why=r.why) for r in recommend_coverage(state.answers)],
                      note=edits.get("note", ""), dismissed=dismissed, approved=bool(edits.get("approved")),
                      approved_at=edits.get("approved_at"))
