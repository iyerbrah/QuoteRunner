"""
Six FICTIONAL insurance carriers, each with its own quote portal.

Real carriers only give portal access to licensed, appointed brokers, so these
stand in for them. They differ the way real portals do: field names and labels,
revenue in dollars on one and in thousands on another, dates as MM/DD/YYYY or
YYYY-MM-DD, their own class names, pages that show fields only for some
classes, and their own appetite and pricing rules.

The sixth, Bramblecote Mutual, doesn't use the shared portal at all: its own
markup, labels and flow (app/routes/unseen_portal.py), to show the agent copes
with a portal it has never seen.

The submission agent (app/agent/submit_browser.py) knows none of this: it
drives each portal in a browser like any other website. The appetite matcher
(app/agent/appetite.py) reads only the published guides.
"""

import re

from app.carriers import bramblecote, granite, harborline, lakeside, prairie, ridgeline
from app.carriers.base import (AppetiteRule, Carrier, Decision, Page, PortalField,  # noqa: F401 (re-exported)
                               to_int)

CARRIERS: dict[str, Carrier] = {c.slug: c for c in [
    granite.CARRIER, harborline.CARRIER, lakeside.CARRIER, ridgeline.CARRIER, prairie.CARRIER, bramblecote.CARRIER]}

# Carriers whose portal the agent was never shown (it gets through with app/agent/fallback.py).
# The quotes and appetite evals cover the five shared-template portals; these are measured
# on their own by evals/unseen_eval.py, so their numbers never mix with the others.
UNSEEN = {"bramblecote"}


def visible(field: PortalField, values: dict) -> bool:
    """Is this field shown, given what's been entered so far?"""
    if field.show_if is None:
        return True
    other, wanted = field.show_if
    return values.get(other) in wanted


def validate_page(carrier: Carrier, page: int, form: dict, earlier: dict) -> tuple[dict, list[dict]]:
    """What a portal does with one submitted page: check each shown field.
    Returns (clean data, errors as {"field", "message"})."""
    data, errors = {}, []
    values = {**earlier, **{k: (v or "").strip() for k, v in form.items()}}
    for f in carrier.page_fields(page):
        if not visible(f, values):
            continue
        raw = (form.get(f.name) or "").strip()
        if not raw:
            if f.required:
                errors.append({"field": f.name, "message": f"{f.label} is required."})
            continue
        try:
            if f.type == "number":
                if not re.fullmatch(r"\d+", raw):
                    raise ValueError(f"{f.label} must be a whole number.")
                data[f.name] = int(raw)
            elif f.type == "money":
                pattern = r"\d{1,3}(,\d{3})*|\d+" if carrier.hazards.get("strict_money") else r"\$?\s?[\d,]+"
                if not re.fullmatch(pattern, raw):
                    raise ValueError(f"{f.label}: digits only (commas allowed).")
                data[f.name] = to_int(raw)
            elif f.type in ("select", "yes_no"):
                if raw not in f.options:
                    raise ValueError(f"{f.label}: {raw!r} is not an option.")
                data[f.name] = raw
            elif f.type == "checkbox":
                data[f.name] = True
            elif f.type == "date" and f.pattern is None:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                    raise ValueError(f"{f.label}: use the date picker (YYYY-MM-DD).")
                data[f.name] = raw
            else:
                if f.pattern and not re.fullmatch(f.pattern, raw):
                    raise ValueError(f.pattern_error or f"{f.label} isn't in the right format.")
                data[f.name] = raw
        except ValueError as e:
            errors.append({"field": f.name, "message": str(e)})
    return data, errors


def validate_form(carrier: Carrier, form: dict) -> tuple[dict, list[str]]:
    """Every page at once (for tests and the offline checks): (clean data, error messages)."""
    data, messages = {}, []
    for page in carrier.pages:
        clean, errors = validate_page(carrier, page.number, form, data)
        data.update(clean)
        messages += [e["message"] for e in errors]
    return data, messages
