"""
The submission agent: takes an approved application into each chosen carrier's
portal and brings back a quote, a decline, or what's missing.

Per carrier (in parallel, at most config.PORTAL_PARALLEL browsers at once):

  open the portal ──> sign-in page?  sign in (again, if the session expired)
                 ──> a form page?    read its fields, map them (LLM, names only,
                                     cached per page), fill every value from the
                                     application in code, submit
                     errors shown?   fix FORMAT only (a date's format, commas),
                                     once; never a different value
                     503?            submit the page again, up to twice
                 ──> review page?    tick the confirmation, submit
                 ──> result page?    read the quote or decline. A decline that
                                     names a higher deductible is retried once,
                                     only within the range the broker approved

The loop doesn't care how pages are fetched: PlaywrightDriver drives headless
Chromium (production and the evals); HttpDriver posts the same forms over
HTTP (unit tests, where a browser would only make them slow).

Every step can also be reported to a live feed (feed=, see app/agent/run_feed.py)
so the broker can watch the run: sign-ins, pages (with a screenshot), the field
mapping's decisions (names only), recoveries, retries, questions and results.
"""

import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from typing import Callable, Optional

from app import config, llm, tracing
from app.agent.submit import (FieldMap, Payload, QuoteResult, apply_transform, build_payload, date_format,
                              get_mapping, read_form)
from app.agent import fallback
from app.carriers import CARRIERS

MAX_LOGINS = 3
MAX_UNAVAILABLE_RETRIES = 2
MAX_STEPS = 20
PlaywrightTimeout = TimeoutError     # replaced by Playwright's own when a browser is used


@dataclass
class PageState:
    url: str            # path, e.g. /portals/granite/quote/2
    status: int
    html: str


class Driver:
    """What the agent needs from a browser: open a page; fill the page's form and submit it."""

    def goto(self, path: str) -> PageState: ...
    def submit(self, values: dict[str, str]) -> PageState: ...
    def close(self) -> None: ...

    def screenshot(self) -> Optional[bytes]:
        """A JPEG of the page as the agent sees it, for the live feed. None: this driver can't."""
        return None


# The live feed: feed(carrier, kind, text, status=None, shot_bytes=None). app.agent.run_feed.Feed is one.
Feed = Callable[..., None]


def say(feed: Optional[Feed], slug: str, kind: str, text: str, status: Optional[str] = None,
        driver: Optional[Driver] = None) -> None:
    """Report one step to the live feed, with a screenshot of the page when a driver is given."""
    if feed is None:
        return
    shot = None
    if driver is not None:
        try:
            shot = driver.screenshot()
        except Exception:       # a missing picture never stops a run
            shot = None
    feed(slug, kind, text, status=status, shot_bytes=shot)


def page_label(page: PageState) -> str:
    """'Page 2 of 3', from the page's address and its list of steps (the last step is Review)."""
    number = page.url.split("?")[0].rsplit("/", 1)[-1]
    steps = re.search(r'<ol class="steps".*?</ol>', page.html, re.S)
    total = steps.group(0).count("<li") - 1 if steps else 0
    if number.isdigit() and total >= int(number):
        return f"Page {number} of {total}"
    return f"Page {number}" if number.isdigit() else "A form page"


def result_text(result: QuoteResult) -> str:
    """One line for the feed: what the carrier answered."""
    if result.status == "quoted":
        premium = f"${result.premium:,} a year" if result.premium else "a premium"
        deductible = f", ${result.deductible:,} deductible" if result.deductible else ""
        return f"Quoted {premium}{deductible}."
    if result.status == "declined":
        return f"Declined: {result.reason}" if result.reason else "Declined."
    return result.reason or result.status.replace("_", " ").capitalize() + "."


# ---------------------------------------------------------------------------
# Reading pages (code)
# ---------------------------------------------------------------------------
def page_kind(page: PageState) -> str:
    if page.status == 503:
        return "unavailable"
    html = page.html
    if 'id="result"' in html:
        return "result"
    if 'name="password"' in html:
        return "login"
    if 'name="attest"' in html:
        return "confirm"
    if 'id="portal-form"' in html:
        return "form"
    return "unknown"


class _Pairs(HTMLParser):
    """The <dt>/<dd> pairs and inline errors of a page, as text."""

    def __init__(self):
        super().__init__()
        self.pairs, self.errors, self._tag, self._key, self._text, self._error_field = {}, {}, None, None, [], None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("dt", "dd"):
            self._tag, self._text = tag, []
        elif tag == "p" and "error" in (a.get("class") or "") and "hidden" not in a:
            self._tag, self._text, self._error_field = "error", [], (a.get("id") or "")[2:]

    def handle_endtag(self, tag):
        text = " ".join("".join(self._text).split())
        if tag == "dt" and self._tag == "dt":
            self._key = text
        elif tag == "dd" and self._tag == "dd" and self._key:
            self.pairs[self._key] = text
        elif tag == "p" and self._tag == "error":
            if text:
                self.errors[self._error_field] = text
        else:
            return
        self._tag = None

    def handle_data(self, data):
        if self._tag:
            self._text.append(data)


def read_pairs(html: str) -> _Pairs:
    reader = _Pairs()
    reader.feed(html)
    return reader


def dollars(text: str) -> Optional[int]:
    digits = re.sub(r"[^\d]", "", text or "")
    return int(digits) if digits else None


def read_result(html: str, result: QuoteResult) -> None:
    shown = read_pairs(html).pairs
    status = shown.get("Status", "").lower()
    result.status = status if status in ("quoted", "declined") else "error"
    result.reference = shown.get("Reference", "")
    result.premium = dollars(shown.get("Annual premium", ""))
    result.limit_per_occurrence = dollars(shown.get("Each occurrence", ""))
    result.limit_aggregate = dollars(shown.get("Aggregate", ""))
    result.deductible = dollars(shown.get("Deductible", ""))
    exclusions = shown.get("Exclusions", "")
    result.exclusions = [] if exclusions in ("", "None") else exclusions.split("; ")
    result.notes = [n for n in shown.get("Notes", "").split("; ") if n]
    result.expires_on = shown.get("Quote valid until", "")
    result.reason = shown.get("Reason", "")
    result.condition = shown.get("Would reconsider with", "")


# ---------------------------------------------------------------------------
# Fixing what a portal rejected: format only, never the value
# ---------------------------------------------------------------------------
def reformat(field, m: FieldMap, value, sent: str) -> Optional[str]:
    """Another way to write the SAME value, or None. Dates swap format; money drops commas
    and dollar signs. Anything else the portal rejects is reported, not changed."""
    if m.transform == "date":
        other = "%Y-%m-%d" if date_format(field) == "%m/%d/%Y" else "%m/%d/%Y"
        return date.fromisoformat(str(value)).strftime(other)
    plain = sent.replace(",", "").replace("$", "").strip()
    return plain if plain != sent else None


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------
def deductible_retry(result: QuoteResult, answers: dict, allowed_max: Optional[int]) -> Optional[int]:
    """The deductible to retry with, if the decline named one the broker approved."""
    needed = dollars(result.condition) if "deductible" in result.condition.lower() else None
    current = answers.get("deductible") or 0
    if needed is None or allowed_max is None or not current < needed <= allowed_max:
        return None
    return needed


def submit_to_carrier(slug: str, answers: dict, driver: Driver, retry_deductible_max: Optional[int] = None,
                      session_id: Optional[str] = None, feed: Optional[Feed] = None) -> QuoteResult:
    carrier, start = CARRIERS[slug], time.perf_counter()
    result = QuoteResult(carrier=slug, carrier_name=carrier.name, status="error")
    say(feed, slug, "start", f"Opening {carrier.name}'s portal.")
    try:
        run(slug, dict(answers), driver, result, session_id, feed)
        retry_with = deductible_retry(result, answers, retry_deductible_max) if result.status == "declined" else None
        if retry_with:
            first = result.model_copy()
            say(feed, slug, "retry", f"Declined at a ${first.deductible or answers.get('deductible', 0):,} "
                                     f"deductible. Trying again with ${retry_with:,}, within the "
                                     f"${retry_deductible_max:,} you approved.")
            result = QuoteResult(carrier=slug, carrier_name=carrier.name, status="error")
            started = time.perf_counter()
            run(slug, {**answers, "deductible": retry_with}, driver, result, session_id, feed)
            result.retried = (f"Declined at a ${first.deductible or answers.get('deductible', 0):,} deductible "
                              f"({first.reason}); resubmitted with ${retry_with:,}, within the approved "
                              f"${retry_deductible_max:,}.")
            result.recovered = first.recovered + result.recovered
            tracing.log_portal_step(slug, "retry", started, ok=result.status == "quoted")
    except llm.BudgetExceeded:
        raise
    except Exception as e:  # one broken portal must not stop the others
        result.status = "error"
        result.reason = "The portal didn't respond as expected, so the agent stopped on this carrier."
        tracing.log_portal_step(slug, "error", start, ok=False, error=f"{type(e).__name__}: {e}")
    result.seconds = round(time.perf_counter() - start, 2)
    say(feed, slug, "result", result_text(result), status=result.status,
        driver=driver if result.status in ("quoted", "declined") else None)
    return result


def run(slug: str, answers: dict, driver: Driver, result: QuoteResult, session_id: Optional[str],
        feed: Optional[Feed] = None) -> None:
    started = time.perf_counter()
    page = driver.goto(f"/portals/{slug}/quote/new")
    logins = unavailable = 0
    fixed: set[str] = set()
    shown: set[str] = set()         # form pages already reported to the feed
    for _ in range(MAX_STEPS):
        kind = page_kind(page)
        if kind == "login":
            logins += 1
            if logins > MAX_LOGINS:
                raise RuntimeError("could not stay signed in")
            if logins > 1:
                result.recovered.append("Signed in again after the portal ended the session")
                say(feed, slug, "recover", "The portal ended the session. Signed in again.")
            else:
                say(feed, slug, "login", "Signed in with the agency's portal login.")
            page = driver.submit({"agency_code": config.PORTAL_AGENCY_CODE, "password": config.PORTAL_PASSWORD})
            tracing.log_portal_step(slug, "login", started, attempts=logins)
        elif kind == "unavailable":
            unavailable += 1
            if unavailable > MAX_UNAVAILABLE_RETRIES:
                raise RuntimeError("the portal kept failing (503)")
            result.recovered.append("Submitted a page again after a temporary error (503)")
            say(feed, slug, "recover", "The portal returned an error (503). Tried again.")
            tracing.log_portal_step(slug, "503", started, ok=False, error="503 Service Unavailable")
            page = driver.goto(page.url)
        elif kind == "form":
            page_started = time.perf_counter()
            fields = read_form(page.html)
            first_look = page.url not in shown
            if first_look:
                shown.add(page.url)
                say(feed, slug, "page", page_label(page), driver=driver)
            mapping = get_mapping(slug, fields, session_id)
            if first_look:
                for f in fields:      # the mapping's decisions: names only, never values
                    if mapping.get(f.name) and mapping[f.name].source:
                        say(feed, slug, "map", f"{f.label} → {mapping[f.name].source}")
            payload = build_payload(mapping, fields, answers, earlier=result.sent)
            if payload.unmatched:
                result.status = "not_offered"
                result.reason = f"{CARRIERS[slug].name}'s form has no {payload.unmatched[0]}, so nothing was sent."
                return
            if payload.missing:
                result.status = "needs_info"
                result.missing = [text for _, text in payload.missing]
                result.missing_fields = [ours for ours, _ in payload.missing if ours]
                result.reason = f"{CARRIERS[slug].name} needs: {', '.join(result.missing)}."
                say(feed, slug, "question", result.reason, status="needs_info")
                return
            errors = read_pairs(page.html).errors
            if errors and page.status == 422:
                payload = fix_formats(errors, fields, mapping, payload, answers, fixed)
                names = {f.name: f.label for f in fields}
                say(feed, slug, "recover", "The portal didn't accept the format of "
                    f"{', '.join(names.get(n, n) for n in errors)}. Sent the same value written another way.")
            else:
                say(feed, slug, "fill", f"Filled {len(payload.values)} fields from the approved application.")
            result.sent.update(payload.values)
            result.sources.update(payload.sources)
            here = page.url
            page = driver.submit(payload.values)
            tracing.log_portal_step(slug, f"page {here.rsplit('/', 1)[-1]}", page_started, ok=page.status != 422)
        elif kind == "confirm":
            say(feed, slug, "page", "Review page: ticked the confirmation and submitted.", driver=driver)
            page = driver.submit({"attest": "yes"})
        elif kind == "result":
            read_result(page.html, result)
            tracing.log_portal_step(slug, "submit", started, ok=True)
            return
        else:   # a page this loop doesn't recognise: the bounded model fallback picks one checked action
            page = fallback.step(slug, page, driver, answers, result, session_id,
                                 report=lambda text: say(feed, slug, "fallback", text, driver=driver))
            if page is None:      # finished there: a result read, info needed, or a broker needed
                return
    raise RuntimeError("too many steps")


def fix_formats(errors: dict, fields, mapping, payload: Payload, answers: dict, fixed: set) -> Payload:
    """The portal rejected some values: try each once in another format, else stop."""
    by_name = {f.name: f for f in fields}
    for name, message in errors.items():
        m, field = mapping.get(name), by_name.get(name)
        if name in fixed or m is None or field is None or not m.source or m.source not in answers:
            raise RuntimeError(f"the portal rejected {name}: {message}")
        sent = apply_transform(m, answers[m.source], field)
        other = reformat(field, m, answers[m.source], sent or "")
        if other is None:
            raise RuntimeError(f"the portal rejected {name}: {message}")
        payload.values[name] = other
        fixed.add(name)
    return payload


def submit_all(slugs: list[str], answers: dict, make_driver: Callable[[], Driver],
               retry_deductible_max: Optional[int] = None, session_id: Optional[str] = None,
               on_result: Optional[Callable[[QuoteResult], None]] = None,
               feed: Optional[Feed] = None) -> list[QuoteResult]:
    """Submit to each carrier, a few at once, each in its own browser context."""
    def one(slug):
        driver = make_driver()
        try:
            r = submit_to_carrier(slug, answers, driver, retry_deductible_max, session_id, feed)
        finally:
            driver.close()
        if on_result:
            on_result(r)
        return r
    with ThreadPoolExecutor(max_workers=max(1, config.PORTAL_PARALLEL)) as pool:
        results = list(pool.map(tracing.run_in_context(one), slugs))
    order = {"quoted": 0, "needs_info": 1, "declined": 2, "not_offered": 3, "skipped": 4, "error": 5}
    return sorted(results, key=lambda r: (order[r.status], r.premium or 0))


# ---------------------------------------------------------------------------
# Drivers
# ---------------------------------------------------------------------------
class HttpDriver(Driver):
    """Posts forms the way a browser would, over plain HTTP (an httpx or TestClient client)."""

    def __init__(self, client):
        self.client = client
        self.page: Optional[PageState] = None

    def _state(self, response) -> PageState:
        self.page = PageState(url=response.url.path + (f"?{response.url.query.decode()}"
                                                       if getattr(response.url, "query", b"") else ""),
                              status=response.status_code, html=response.text)
        return self.page

    def goto(self, path: str) -> PageState:
        return self._state(self.client.get(path, follow_redirects=True))

    def submit(self, values: dict[str, str]) -> PageState:
        action = re.search(r'<form[^>]*action="([^"]+)"', self.page.html).group(1)
        hidden = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', self.page.html))
        return self._state(self.client.post(action, data={**hidden, **values}, follow_redirects=True))

    def close(self) -> None:
        pass


class PlaywrightDriver(Driver):
    """Headless Chromium. Fills fields one by one in page order, so the page's own scripts
    run (fields that appear for some answers, formatting on blur), then clicks submit.
    Playwright's sync API belongs to the thread that started it, so each driver starts
    its own browser in the worker thread that uses it, and closes it when done."""

    def __init__(self, base_url: Optional[str] = None):
        global PlaywrightTimeout
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        from playwright.sync_api import sync_playwright
        self.playwright = sync_playwright().start()
        self.browser = self.playwright.chromium.launch(headless=True, executable_path=config.CHROMIUM_PATH)
        self.context = self.browser.new_context(base_url=base_url or config.PORTAL_BASE_URL,
                                                viewport={"width": 1024, "height": 768})
        self.context.set_default_timeout(config.PORTAL_TIMEOUT_MS)
        self.page = self.context.new_page()
        self.last_status = 200
        self.page.on("response", self._on_response)

    def _on_response(self, response):
        if response.request.is_navigation_request() and response.request.frame == self.page.main_frame:
            self.last_status = response.status

    def _state(self) -> PageState:
        self.page.wait_for_load_state("domcontentloaded")
        url = self.page.url.split("://", 1)[-1]
        return PageState(url=url[url.index("/"):] if "/" in url else "/", status=self.last_status,
                         html=self.page.content())

    def goto(self, path: str) -> PageState:
        self.page.goto(path)
        return self._state()

    def submit(self, values: dict[str, str]) -> PageState:
        form = self.page.locator("form").first
        for name, value in values.items():
            el = form.locator(f'[name="{name}"]')
            if el.count() == 0 or not el.is_enabled():
                continue
            tag = el.evaluate("e => e.tagName.toLowerCase() + ':' + (e.type || '')")
            if tag.startswith("select"):
                el.select_option(value)
            elif tag.endswith(":checkbox"):
                el.check()
            else:
                el.fill(value)
                el.dispatch_event("change")
        try:
            with self.page.expect_navigation(timeout=config.PORTAL_TIMEOUT_MS):
                form.locator('button[type="submit"]').click()
        except PlaywrightTimeout:
            # The page's own checks stopped the submit: its inline errors are on the page now.
            self.last_status = 422
        return self._state()

    def screenshot(self) -> Optional[bytes]:
        return self.page.screenshot(type="jpeg", quality=50)

    def close(self) -> None:
        self.context.close()
        self.browser.close()
        self.playwright.stop()


def default_driver() -> Driver:
    return PlaywrightDriver()
