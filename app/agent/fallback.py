"""
The fallback for portal pages the agent doesn't recognise.

The run loop (app/agent/submit_browser.py) knows the shared portal's pages by their markup:
a sign-in form, a form page, a confirmation box, a result. A carrier that builds its portal
differently (app/routes/unseen_portal.py) gives pages it can't place. For those, and only
those, the model picks ONE next action from a fixed menu, by name:

  login         sign in (code fills the agency's own credentials)
  fill_form     code reads the boxes, maps them like any form page (names only), fills
                every value from the approved application, and submits
  choose        pick an option of a radio group about the request (group name + option value)
  check         tick a checkbox (by name): only one that keeps the request an indication
  click         press a button or follow a link (by its text)
  read_result   name the label next to the premium (or the decline reason); code reads the cell
  give_up       nothing here moves the quote forward

The model never writes a value. Code checks every action against the page as parsed and
against the policy before doing it: the element must exist; nothing that binds, buys,
pays or signs is ever clicked or ticked; a premium must be a dollar amount in the cell
next to a label that is really on the page. A refused action costs a step. After
MAX_STEPS fallback steps for one carrier the agent stops and says a broker is needed.
"""

import json
import re
import time
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Callable, Literal, Optional

from pydantic import BaseModel, ValidationError

from app import config, llm, tracing
from app.agent.submit import QuoteResult, build_payload, get_mapping, read_form
from app.carriers import CARRIERS

MAX_STEPS = 10          # fallback steps per carrier per run, refused ones included
MAX_LOGINS = 3

# Never clicked, chosen or ticked: anything that commits money or coverage, or ends the session.
FORBIDDEN = re.compile(r"\b(bind|binding|bound|binder|purchase|buy|pay|payment|checkout|e-?sign|sign out|"
                       r"log ?out|cancel|delete|withdraw)\b", re.I)
# The only checkboxes the agent ticks: ones that say the request stays a quote or indication.
INDICATION_ONLY = re.compile(r"\b(indication|quote) only\b|\bno,? (do not |don't )?bind\b|\bnot a bind", re.I)
DOLLARS = re.compile(r"^(?:US)?\$\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?$")

ActionName = Literal["login", "fill_form", "choose", "check", "click", "read_result", "give_up"]


class Action(BaseModel):
    action: ActionName
    target: Optional[str] = None            # button/link text, checkbox name or radio group name
    option: Optional[str] = None            # for choose: the option's value
    premium_label: Optional[str] = None     # for read_result
    decline_label: Optional[str] = None
    reference_label: Optional[str] = None


# ---------------------------------------------------------------------------
# Reading the page (code)
# ---------------------------------------------------------------------------
def _clean(text: str) -> str:
    return " ".join(text.split())


class PageView(HTMLParser):
    """What a person sees on the page: heading, text, boxes, buttons, links, label/value rows."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.heading, self.words = "", []
        self.inputs: list[dict] = []        # {"kind", "name", "id", "value", "label", "question"}
        self.buttons: list[str] = []        # submit buttons' text
        self.links: list[dict] = []         # {"text", "href"}
        self.rows: list[list[str]] = []     # table rows / dt-dd pairs, as cell texts
        self.label_for: dict[str, str] = {}
        self._buf: dict[str, list] = {}
        self._skip, self._label, self._legend, self._row, self._dl = 0, None, "", None, False
        self._href = None

    def _open(self, key):
        self._buf[key] = []

    def _close(self, key) -> str:
        return _clean("".join(self._buf.pop(key, [])))

    def handle_starttag(self, tag, attrs):
        a = {k: (v if v is not None else "") for k, v in attrs}
        if tag in ("script", "style", "title"):
            self._skip += 1
        elif tag in ("h1", "h2") and not self.heading:
            self._open("heading")
        elif tag == "label":
            self._label = {"for": a.get("for"), "inputs": []}
            self._open("label")
        elif tag == "legend":
            self._open("legend")
        elif tag == "button" and a.get("type", "submit") == "submit":
            self._open("button")
        elif tag == "a" and a.get("href"):
            self._href = a["href"]
            self._open("a")
        elif tag == "tr":
            self._row = []
        elif tag == "dt" and self._row is None:
            self._row, self._dl = [], True
        if tag in ("th", "td", "dt", "dd"):
            self._open("cell")
        elif tag in ("input", "select", "textarea"):
            kind = (a.get("type") or "text").lower() if tag == "input" else tag
            if kind == "hidden":
                return
            if kind == "submit":
                self.buttons.append(_clean(a.get("value") or "Submit"))
                return
            item = {"kind": kind, "name": a.get("name", ""), "id": a.get("id"), "label": "",
                    "value": a.get("value") or ("on" if kind in ("checkbox", "radio") else ""),
                    "question": self._legend}
            self.inputs.append(item)
            if self._label is not None:
                self._label["inputs"].append(item)

    def handle_endtag(self, tag):
        if tag in ("script", "style", "title"):
            self._skip = max(0, self._skip - 1)
        elif tag in ("h1", "h2") and "heading" in self._buf:
            self.heading = self._close("heading")
        elif tag == "label" and self._label is not None:
            text = self._close("label")
            if self._label["for"]:
                self.label_for[self._label["for"]] = text
            for item in self._label["inputs"]:
                item["label"] = item["label"] or text
            self._label = None
        elif tag == "legend":
            self._legend = self._close("legend")
        elif tag == "fieldset":
            self._legend = ""
        elif tag == "button" and "button" in self._buf:
            self.buttons.append(self._close("button"))
        elif tag == "a" and "a" in self._buf:
            self.links.append({"text": self._close("a"), "href": self._href})
        elif tag in ("th", "td", "dt", "dd") and "cell" in self._buf:
            text = self._close("cell")
            if self._row is not None:
                self._row.append(text)
            if tag == "dd" and self._dl:
                self.rows.append(self._row)
                self._row, self._dl = None, False
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._skip:
            return
        for buf in self._buf.values():
            buf.append(data)
        self.words.append(data)

    # --- what the page offers ---
    def finish(self) -> "PageView":
        for item in self.inputs:
            if not item["label"] and item["id"] in self.label_for:
                item["label"] = self.label_for[item["id"]]
        return self

    @property
    def text(self) -> str:
        return _clean(" ".join(self.words))

    def of_kind(self, *kinds) -> list[dict]:
        return [i for i in self.inputs if i["kind"] in kinds and i["name"]]

    @property
    def checkboxes(self) -> dict[str, dict]:
        return {i["name"]: i for i in self.of_kind("checkbox")}

    @property
    def radio_groups(self) -> dict[str, dict]:
        groups = {}
        for i in self.of_kind("radio"):
            g = groups.setdefault(i["name"], {"question": i["question"], "options": {}})
            g["options"][i["value"]] = i["label"]
        return groups

    @property
    def fillable(self) -> list[dict]:
        return [i for i in self.inputs if i["name"] and i["kind"] not in ("checkbox", "radio", "password",
                                                                           "button", "reset", "file", "image")]

    @property
    def cells(self) -> dict[str, str]:
        """Label -> the cell next to it, for rows of a table or a definition list."""
        return {row[0]: row[1] for row in self.rows if len(row) >= 2 and row[0]}

    def link(self, text: str) -> Optional[dict]:
        return next((link for link in self.links if same(link["text"], text)), None)


def view(html: str) -> PageView:
    reader = PageView()
    reader.feed(html)
    return reader.finish()


def same(a: Optional[str], b: Optional[str]) -> bool:
    return bool(a) and bool(b) and _clean(a).lower() == _clean(b).lower()


# ---------------------------------------------------------------------------
# Checking the model's action (code, before anything happens)
# ---------------------------------------------------------------------------
def check(action: Action, page: PageView) -> Optional[str]:
    """None if the action may be done on this page; otherwise why not, in a plain sentence."""
    a = action.action
    if a == "login":
        if len(page.of_kind("password")) != 1 or not page.fillable:
            return "there's no sign-in form on this page"
    elif a == "fill_form":
        if not page.fillable:
            return "there are no boxes to fill on this page"
    elif a == "click":
        button = next((b for b in page.buttons if same(b, action.target)), None)
        link = page.link(action.target or "")
        if button is None and link is None:
            return f"there's no button or link called “{action.target}” on this page"
        if FORBIDDEN.search(action.target or ""):
            return f"“{action.target}” would bind, pay or leave: never allowed"
        if button is None and not (link["href"] or "").startswith("/"):
            return f"“{action.target}” leads off the carrier's site"
    elif a == "check":
        box = page.checkboxes.get(action.target or "")
        if box is None:
            return f"there's no checkbox called “{action.target}” on this page"
        if not INDICATION_ONLY.search(box["label"]):
            return f"“{box['label'] or action.target}” doesn't keep this an indication: only those are ticked"
    elif a == "choose":
        group = page.radio_groups.get(action.target or "")
        if group is None:
            return f"there's no choice called “{action.target}” on this page"
        if action.option not in group["options"]:
            return f"“{action.option}” isn't one of the options for “{group['question'] or action.target}”"
        if FORBIDDEN.search(group["options"][action.option] or "") or FORBIDDEN.search(group["question"]):
            return f"“{group['options'][action.option]}” would bind or pay: never allowed"
    elif a == "read_result":
        if page.fillable or page.checkboxes or page.radio_groups or page.of_kind("password"):
            return "this page still asks for something, so it isn't the carrier's answer"
        cells = page.cells
        named = [x for x in (action.premium_label, action.decline_label, action.reference_label) if x]
        if not (action.premium_label or action.decline_label):
            return "name the label next to the premium or the decline reason"
        if action.premium_label and action.decline_label:
            return "a result is either a premium or a decline, not both"
        for label in named:
            if label not in cells:
                return f"there's no “{label}” on this page"
        if action.premium_label and premium_from(cells[action.premium_label], page) is None:
            return f"“{cells[action.premium_label]}” next to “{action.premium_label}” isn't a dollar amount"
        if action.decline_label and not cells[action.decline_label]:
            return f"“{action.decline_label}” is empty"
    return None


def premium_from(cell: str, page: PageView) -> Optional[int]:
    """A whole-dollar amount written as dollars ("$4,210"), that really is on the page."""
    m = DOLLARS.match(cell.strip())
    if not m:
        return None
    amount = int(m.group(1).replace(",", ""))
    return amount if amount > 0 and cell.strip() in page.text else None


# ---------------------------------------------------------------------------
# Asking the model (names and labels only)
# ---------------------------------------------------------------------------
PROMPT = """You help an insurance submission agent through a carrier's web portal it has never seen.
The agent is asking for a general liability quote (an "indication") for a business whose
application a broker has already approved. Look at the page and choose ONE next action:
- login: the page asks the agency to sign in. The agent types its own credentials.
- fill_form: the page asks for facts about the business. The agent fills every box from the
  approved application and submits the form.
- choose: the page asks a multiple-choice question about the request itself (target: the radio
  group's name, option: the option's value). We want general liability.
- check: tick one checkbox (target: its name), only one that keeps this a quote or indication.
- click: press a button or follow a link (target: its exact text), e.g. to continue or to send
  the request once the boxes above it are ticked or chosen.
- read_result: the page shows the carrier's answer. Give the exact row label next to the premium
  (premium_label) or, for a decline, next to the reason (decline_label); reference_label is the
  label of the quote's number, if shown.
- give_up: nothing on this page moves the request forward.
Never bind, purchase, pay, sign or sign out. You never type values: only names, texts and labels
exactly as they appear on the page. "done_here" lists what the agent already did on this page;
"refused" lists actions the agent refused and why."""


def describe(page: PageView, url: str, done: list[str], refused: list[str]) -> dict:
    return {"address": url.split("?")[0], "heading": page.heading, "text": page.text[:1500],
            "buttons": page.buttons, "links": [link["text"] for link in page.links],
            "checkboxes": [{"name": n, "label": c["label"]} for n, c in page.checkboxes.items()],
            "radio_groups": [{"name": n, "question": g["question"],
                              "options": [{"value": v, "label": t} for v, t in g["options"].items()]}
                             for n, g in page.radio_groups.items()],
            "boxes_to_fill": [i["label"] or i["name"] for i in page.fillable],
            "sign_in_form": bool(page.of_kind("password")),
            "row_labels": list(page.cells), "done_here": done, "refused": refused}


def _choice(values: list[str]) -> dict:
    return {"type": ["string", "null"], "enum": [*dict.fromkeys(values), None]} if values else \
        {"type": ["string", "null"]}


def _tool(page: PageView) -> dict:
    targets = page.buttons + [link["text"] for link in page.links] + list(page.checkboxes) + list(page.radio_groups)
    options = [v for g in page.radio_groups.values() for v in g["options"]]
    labels = list(page.cells)
    return {"type": "function", "function": {
        "name": "next_action", "description": "The one next action on this portal page.",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": list(ActionName.__args__)},
            "target": _choice(targets), "option": _choice(options),
            "premium_label": _choice(labels), "decline_label": _choice(labels),
            "reference_label": _choice(labels)},
            "required": ["action"]}}}


def ask(page: PageView, url: str, done: list[str], refused: list[str], session_id: Optional[str]) -> Optional[Action]:
    message = llm.chat([{"role": "system", "content": PROMPT},
                        {"role": "user", "content": json.dumps(describe(page, url, done, refused), indent=1)}],
                       tools=[_tool(page)], tool_choice={"type": "function", "function": {"name": "next_action"}},
                       model_role="agent", session_id=session_id, purpose="portal_fallback")
    try:
        return Action.model_validate(json.loads(message.tool_calls[0].function.arguments))
    except (TypeError, IndexError, AttributeError, KeyError, json.JSONDecodeError, ValidationError):
        return None


# ---------------------------------------------------------------------------
# One fallback step
# ---------------------------------------------------------------------------
@dataclass
class Progress:
    """The fallback's memory for one carrier's run."""
    steps: int = 0
    logins: int = 0
    url: str = ""
    ticked: dict = field(default_factory=dict)     # checkbox name -> its value (from the page)
    chosen: dict = field(default_factory=dict)     # radio name -> option value (from the page)
    done: list = field(default_factory=list)       # what was done on this page, for the model
    refused: list = field(default_factory=list)


def progress_for(driver, result: QuoteResult) -> Progress:
    """Kept on the driver (one per carrier), one Progress per run (a resubmission starts afresh)."""
    runs = driver.__dict__.setdefault("fallback_runs", {})
    return runs.setdefault(id(result), Progress())


def history(driver) -> list[dict]:
    """Every fallback step this driver took, refused ones included (for the evals)."""
    return driver.__dict__.setdefault("fallback_log", [])


def submit(driver, values: dict, radios: dict):
    """Submit the page's form. A real browser gets the radio buttons clicked in the page first
    (the driver fills boxes by name, which a radio group shares); over HTTP they are posted."""
    browser_page = getattr(driver, "page", None)
    if radios and hasattr(browser_page, "locator"):
        for name, value in radios.items():
            browser_page.locator(f'input[type="radio"][name="{name}"][value="{value}"]').check()
        return driver.submit(values)
    return driver.submit({**values, **radios})


def step(slug: str, page, driver, answers: dict, result: QuoteResult, session_id: Optional[str],
         report: Optional[Callable[[str], None]] = None):
    """One step on a page the run loop doesn't recognise. Returns the next page, or None when
    this carrier is finished (a result read, more information needed, or a broker needed)."""
    started = time.perf_counter()
    say = report or (lambda text: None)
    state = progress_for(driver, result)
    if page.url != state.url:
        state.url, state.ticked, state.chosen, state.done, state.refused = page.url, {}, {}, [], []
    state.steps += 1
    if state.steps > MAX_STEPS:
        return stop(result, f"Stopped after {MAX_STEPS} steps on unfamiliar pages of this portal; "
                            "a broker needs to finish this one.", say)
    seen = view(page.html)
    action = ask(seen, page.url, state.done, state.refused, session_id)
    problem = "the model's answer couldn't be read" if action is None else check(action, seen)
    entry = {"carrier": slug, "url": page.url.split("?")[0], "action": action.model_dump() if action else None,
             "ok": problem is None, "refused": problem}
    history(driver).append(entry)
    if problem:
        tried = f"{action.action} {action.target or ''}".strip() if action else "?"
        state.refused.append(f"{tried}: {problem}")
        say(f"Unfamiliar page: refused the model's suggestion ({problem}).")
        tracing.log_portal_step(slug, "fallback", started, ok=False, error=problem)
        return page
    tracing.log_portal_step(slug, f"fallback {action.action}", started)
    return do(action, seen, slug, page, driver, answers, result, session_id, state, say)


def stop(result: QuoteResult, reason: str, say) -> None:
    result.status, result.reason = "error", reason
    say(reason)
    return None


def do(action: Action, seen: PageView, slug, page, driver, answers, result, session_id, state: Progress, say):
    a = action.action
    if a == "give_up":
        return stop(result, f"An unfamiliar page (“{seen.heading or page.url}”) the agent couldn't get past; "
                            "a broker needs to finish this one.", say)
    if a == "login":
        state.logins += 1
        if state.logins > MAX_LOGINS:
            return stop(result, "The portal kept asking to sign in; a broker needs to finish this one.", say)
        user, secret = seen.fillable[0], seen.of_kind("password")[0]
        say(f"Unfamiliar page: signed in as the agency, “{user['label'] or user['name']}” and "
            f"“{secret['label'] or secret['name']}” (validated)")
        return driver.submit({user["name"]: config.PORTAL_AGENCY_CODE, secret["name"]: config.PORTAL_PASSWORD})
    if a == "check":
        box = seen.checkboxes[action.target]
        state.ticked[action.target] = box["value"]
        state.done.append(f"ticked {action.target}")
        say(f"Unfamiliar page: ticked “{box['label']}” (validated)")
        return page
    if a == "choose":
        group = seen.radio_groups[action.target]
        state.chosen[action.target] = action.option
        state.done.append(f"chose {action.option} for {action.target}")
        say(f"Unfamiliar page: chose “{group['options'][action.option]}” (validated)")
        return page
    if a == "click":
        if any(same(b, action.target) for b in seen.buttons):
            say(f"Unfamiliar page: pressed “{action.target}” (validated)")
            return submit(driver, dict(state.ticked), dict(state.chosen))
        say(f"Unfamiliar page: followed “{action.target}” (validated)")
        return driver.goto(seen.link(action.target)["href"])
    if a == "fill_form":
        return fill(seen, slug, page, driver, answers, result, session_id, state, say)
    return read(action, seen, result, say)


def fill(seen: PageView, slug, page, driver, answers, result: QuoteResult, session_id, state: Progress, say):
    """Like any form page: read the boxes, map them (names only), fill every value in code."""
    names = {i["name"] for i in seen.fillable}
    fields = [f for f in read_form(page.html) if f.name in names]
    mapping = get_mapping(slug, fields, session_id)
    payload = build_payload(mapping, fields, answers, earlier=result.sent)
    carrier = CARRIERS[slug].name
    if payload.unmatched:
        result.status = "not_offered"
        result.reason = f"{carrier}'s form has no {payload.unmatched[0]}, so nothing was sent."
        say(f"Unfamiliar page: {result.reason}")
        return None
    if payload.missing:
        result.status = "needs_info"
        result.missing = [text for _, text in payload.missing]
        result.missing_fields = [ours for ours, _ in payload.missing if ours]
        result.reason = f"{carrier} needs: {', '.join(result.missing)}."
        say(f"Unfamiliar page: {result.reason}")
        return None
    result.sent.update(payload.values)
    result.sources.update(payload.sources)
    say(f"Unfamiliar page: filled {len(payload.values)} boxes from the approved application (validated)")
    return submit(driver, {**state.ticked, **payload.values}, dict(state.chosen))


LIMIT_WORDS = {"limit_per_occurrence": ("each occurrence", "per occurrence"), "limit_aggregate": ("aggregate",),
               "deductible": ("deductible",)}


def read(action: Action, seen: PageView, result: QuoteResult, say) -> None:
    """The carrier's answer, read in code from the cells next to the labels the model named."""
    cells = seen.cells
    if action.reference_label:
        result.reference = cells[action.reference_label]
    if action.decline_label:
        result.status, result.reason = "declined", cells[action.decline_label]
        say(f"Unfamiliar page: read the decline next to “{action.decline_label}” (validated)")
        return None
    result.status, result.premium = "quoted", premium_from(cells[action.premium_label], seen)
    # The rest of the quote, where the page labels it in plain words.
    for label, cell in cells.items():
        words = label.lower()
        for ours, names in LIMIT_WORDS.items():
            m = DOLLARS.match(cell)
            if any(n in words for n in names) and m and getattr(result, ours) is None:
                setattr(result, ours, int(m.group(1).replace(",", "")))
        if ("valid" in words or "expires" in words) and not result.expires_on:
            result.expires_on = cell
        if "exclusion" in words and cell and cell != "None":
            result.exclusions = cell.split("; ")
    say(f"Unfamiliar page: read “{action.premium_label}” ${result.premium:,} (validated)")
    return None
