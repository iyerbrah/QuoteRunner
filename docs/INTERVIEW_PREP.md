# QuoteRunner: interview prep

Questions an AI-engineer or forward-deployed-engineer interviewer at an
insurance AI company is likely to ask about this code, each with an honest
answer and the files to point at. Every number comes from
[README.md](../README.md) or a report in
[evals/reports/](../evals/reports/). Where the repo doesn't settle something,
the answer says so.

Read [PROJECT_WALKTHROUGH.md](PROJECT_WALKTHROUGH.md) for the tour and
[INTAKE_FLOW.md](INTAKE_FLOW.md) for one submission's path through the code.

---

## The one-line idea to come back to

**The model reads; code decides.** The model makes three kinds of forced tool
calls: read a document's facts with quotes, read an owner's answer, and name
which application field a portal field wants. It never writes a value anywhere
a carrier sees it. Python validates, merges, computes, checks and fills.

---

## 1. Design questions

### "Why does the model never write values to the portals?"

Because a wrong value at a carrier is a misrepresentation on an insurance
application, and a model that types values can type one nobody stated. So the
model's job at the portal is only naming: "their `gross_sales_thousands` is our
`annual_revenue_usd`, in thousands." The tool it's forced to call, `map_fields`
(`_map_tool()` in [app/agent/submit.py](../app/agent/submit.py)), has enums for
both sides, so it can only name real fields. It's shown field names, labels,
types and options, never a value. Then `build_payload()` takes every value from
the approved application through a fixed transform (`apply_transform()`).

Evidence: across 318 portal submissions in quotes runs 10 and 11, 0 invented
values, and 100.0% of 2,039 values arrived exactly as the broker approved them.
`test_every_value_sent_comes_from_the_application` in
[tests/test_submit_browser.py](../tests/test_submit_browser.py) checks it on
every run of the tests.

### "How are citations verified?"

Two checks in code, in [app/agent/citations.py](../app/agent/citations.py),
called from `check()` in [app/agent/docs_intake.py](../app/agent/docs_intake.py):

1. **The quote is in the document.** `find_quote()` tries an exact match, then
   one that ignores case, spacing and curly quotes, and returns the character
   span. That span is what the review page highlights.
2. **Code can read the value back out of the quote.** `supports()` parses the
   quote itself: `numbers_in()` ("$620k", "1,250,000", "nine"), `dates_in()`,
   state codes or names, yes/no keywords with negation, industry words. A quote
   that exists but doesn't state the value is dropped.

Each drop is kept with its reason ("quote not found in the document", "the
quote doesn't state this value") and shown to the broker, and written to the
audit trail by `record_extraction()` in
[app/routes/broker.py](../app/routes/broker.py).

A detail worth telling: `KEYWORDS["state_licensed"]` requires the words "state
licens..." because in the bake-off `gpt-5.4-nano` recorded a daycare as
state-licensed from "Licensed for 6 children", which is about capacity.

### "How do you know it doesn't invent values?"

Three layers:

- **By construction.** Document facts need a quote that states them; owner
  answers are validated and text answers must be mostly the owner's own words
  (`grounded()` in [app/agent/intake.py](../app/agent/intake.py)); portal
  values come only from the approved application. Loss totals are computed
  from rows (`compute_losses()`), never read as a total.
- **By measurement.** The eval packets are generated from seeded businesses
  ([evals/packets.py](../evals/packets.py)), so every field's true answer is
  known. "Invented" means a value for a fact no document states. Docs runs 4
  and 5: 0 invented. Owner chat runs 7 and 8: 0 invented in 50 conversations.
  Quotes runs 10 and 11: 0 invented at carriers.
- **On every pull request.** `python -m evals.check`
  ([evals/check.py](../evals/check.py)) fails if an invented value would reach
  a carrier. Its tests break the agent on purpose and confirm the check
  catches it: `test_fails_if_units_stop_being_converted`,
  `test_fails_if_a_value_without_a_source_reaches_a_carrier` and
  `test_fails_if_a_retry_goes_past_the_brokers_limit` in
  [tests/test_eval_check.py](../tests/test_eval_check.py).

The honest caveat: "0 invented" is on generated documents and simulated owners.
Real documents are messier (see section 4).

### "Why a consensus of 3 mapping samples?"

Because one sample was measurably unsafe. In the old design (3 one-page portals,
one mapping call), quotes run 1 sent 11 invented values to carriers (roofers
filed as restaurants). Keeping only what 2 of 3 independent samples agree on
took it to 0 in runs 2 and 3. `learn_mapping()` asks `MAPPING_SAMPLES` times in
parallel and `consensus()` keeps the majority; a field the samples disagree on
is left out, so it becomes "needs info" or "not offered", not a guess.

Then the part that makes the story honest: **consensus isn't enough on its
own.** In quotes run 5, two of three samples agreed on the same wrong field:
dollars incurred in Lakeside's loss-count box, 9 invented values. Fixed by a
rule in `check_mapping()`: a plain number box takes a count unless its own words
say dollars, and a money box never takes a count. Run 6 had 0 invented, but
Lakeside's box stayed empty and came back "needs info", so a line was added to
the prompt to get it right in the first place (run 8). Quotes run 9 found the
same kind of slip in a dropdown: our "other" sent to Prairie as "Service
business" (2 invented). `check_mapping()` now sends "other" only to a catch-all
option (run 10). Tests: `test_dollars_never_go_in_a_count_box_and_counts_never_in_a_money_box`
and `test_other_goes_only_to_a_catch_all_option` in
[tests/test_submit.py](../tests/test_submit.py).

Cost of consensus: 3 calls instead of 1, but only once per form. Mappings are
cached by a hash of the form's fields (`form_hash()`, `PortalMapping` table),
and learning them cost $0.0138–$0.0142 in quotes runs 10 and 11.

### "Why is appetite plain rules, not the model?"

- A carrier's appetite guide is already rules ("At most 1 loss in the past 3
  years"). Writing them as data (`AppetiteRule` in
  [app/carriers/base.py](../app/carriers/base.py)) makes each decision
  explainable in the carrier's own words, which is what a broker needs.
- It's deterministic and testable, and the E4 eval
  ([evals/appetite_eval.py](../evals/appetite_eval.py)) runs offline at no cost.
- A missing fact gives "unsure", never "skip" (`check_rule()` in
  [app/agent/appetite.py](../app/agent/appetite.py)), so a gap can't silently
  lose a market.

Result: on the 50 packets, 0 quotes lost by a skip; hit ratio 75% against 55%
sending to every carrier that has the class; 112 submissions instead of 153 for
the same 84 quotes.

### "How is the approval gate enforced?"

At the endpoint, not the UI. `submit_allowed()` in
[app/agent/workflow.py](../app/agent/workflow.py) requires `state.approved` and
an approved-or-later status. `submit_to_carriers()` and `choose_carriers()` in
[app/routes/broker.py](../app/routes/broker.py) both check it and return 409
otherwise. `approve()` itself refuses while `approval_blockers()` lists any
conflict or missing field. Editing a value after approval withdraws it
(`withdraw_approval()`). The test is
`test_nothing_reaches_a_carrier_before_approval` in
[tests/test_broker.py](../tests/test_broker.py). Every step is an append-only
`Event` row via `log_event()`.

### "Why send conflicts to the broker instead of picking the newest document?"

Because "newest" is a guess about which document is right. The dec page is
last year's, the email is this week's, but the email might be the owner
rounding. `merge()` keeps both values as `Candidate`s with their sources and
leaves the field empty; the broker picks one (`resolve_conflict()`), or the
owner is asked (`owner_questions()` in
[app/agent/owner_chat.py](../app/agent/owner_chat.py) includes conflicting
fields). In docs runs 4 and 5, 100% of 11 planted conflicts were flagged.

### "Why compute loss totals in code?"

Adding up claims is arithmetic, and the window ("3 years before the effective
date") is a rule. The model reads each loss-run row with its quote; `check()`
verifies the date and amount are in that row; `compute_losses()` counts and
sums. A loss run's own count from the model is ignored unless it says zero
(`test_a_loss_run_count_is_never_read_only_computed` in
[tests/test_docs_intake.py](../tests/test_docs_intake.py)). Loss totals were
100% exact in the docs runs.

---

## 2. Reliability questions

### "What happens on a 503, an expired session, or a rejected value?"

All in `run()` in [app/agent/submit_browser.py](../app/agent/submit_browser.py),
which looks at the page (`page_kind()`) rather than assuming where it is:

- **Session expired:** a sign-in page appears mid-run; the agent signs in again
  and continues (the portal keeps saved pages), up to `MAX_LOGINS`.
- **503:** it opens the page again and resubmits, up to
  `MAX_UNAVAILABLE_RETRIES`, then gives up with an error.
- **Value rejected (422):** `fix_formats()` tries each rejected value once in
  another format of the same value (`reformat()`: date format, commas, dollar
  signs). Anything else is reported, never changed
  (`test_a_rejected_value_is_never_changed`).
- **Declined for the deductible:** `deductible_retry()` retries once, only if
  the named deductible is no higher than the broker's `retry_deductible_max`.
- **A portal breaks:** `submit_to_carrier()` catches it so one carrier's error
  doesn't stop the others; a spend-cap stop is the one exception that's
  re-raised.

In quotes runs 10 and 11: 130 portal problems recovered with 0 errors, and 21
deductible retries, each within the broker's limit. In the Golden Kitchen
sample, Harborline's page 2 returned a 503 once, the agent resubmitted, and it
quoted $8,880.

### "Multiple workers: what could go wrong?"

Production runs uvicorn with 2 workers
([deploy/quoterunner.service](../deploy/quoterunner.service)). What's already
shared safely:

- rate limits are counted in Postgres with one atomic upsert
  ([app/limits.py](../app/limits.py)), so two workers can't both let a request
  through;
- submissions, the mapping cache, portal drafts and the audit trail all live in
  the database, not in memory.

What I'd say is weak:

- `submit_to_carriers()` starts the portal run as a **thread in the worker that
  took the request**. A restart or deploy kills it. `load()` marks a run stuck
  in `submitting` as an error after `STALE_AFTER`, so it doesn't spin forever,
  but it doesn't resume.
- The lock in `run_submission()` is a `threading.Lock`, per process.
- `config.PORTAL_PARALLEL` limits browsers within one run, not across runs, so
  two runs at once open more Chromium than one.

Next step: a jobs table that a separate worker process claims with
`SELECT ... FOR UPDATE SKIP LOCKED`, so runs survive restarts and browser count
is capped globally.

### "Postgres or SQLite?"

Postgres in production (`DATABASE_URL`), SQLite when it's unset
(`make_engine()` in [app/db.py](../app/db.py)). SQLModel keeps the code the
same. Two workers writing at once is why production is Postgres. CI runs the
whole test suite twice, on SQLite and on Postgres
([.github/workflows/ci.yml](../.github/workflows/ci.yml)), because
`app/limits.py` uses each database's own insert-on-conflict.

### "How do you debug a bad run in production?"

Each web request gets a trace id ([app/tracing.py](../app/tracing.py)) that
follows work into threads (`run_in_context()`). Every LLM call (`LLMCall`), every
portal step (`PortalStep`) and every audit event (`Event`) carries it. `/ops`
([app/routes/ops.py](../app/routes/ops.py)) shows requests, latency, errors and
calls per submission, with no field values or message text.

### "What about prompt injection in a document?"

The model can't take any action: its outputs are tool arguments with enum
field names. A document can only get a value onto the application if its own
words state that value, and the broker reviews it. The portal-mapping call
never sees document text. What isn't defended: a document that states a false
fact plainly. That's a fraud or review problem, the same as a broker reading it
by hand, and it's why every value shows its source.

---

## 3. Model and cost questions

### "How did you choose the model?"

`python -m evals.bakeoff` ([evals/bakeoff.py](../evals/bakeoff.py)) ran three
candidates on the smoke sets, cheapest first, against hard bars: 0 invented
values, 100% of citations supported, 100% of portal values right. The rule in
[evals/reports/model-selection.json](../evals/reports/model-selection.json):
pin the cheapest candidate that passes every hard bar.

| Model | Invented (E1) | Citations supported | Hard bars | Smoke-set cost |
| --- | --- | --- | --- | --- |
| `gpt-6-luna` | 0 | 100.0% | pass | $0.054 |
| `gpt-5.4-nano` | 1 | 99.1% | fail | $0.096 |
| `gpt-5.4-mini` | 0 | 100.0% | pass | $0.318 |

`config.PRODUCTION_MODEL` is pinned in code, not `.env`, and
`tests/test_model_pin.py` fails if it isn't the bake-off's choice.

### "What does one submission cost?"

About $0.0015 of model cost for extraction plus gap-fill (docs runs 4 and 5; the
simulated owner not included). The owner chat on its own was $0.0019 per
conversation (E3 runs 7 and 8). Portal mappings are learned once per form, then
cached: $0.0138–$0.0142 to learn them in quotes runs 10 and 11. Spend caps per
submission, per day and for evals are checked before every call
(`check_budget()` in [app/llm.py](../app/llm.py)), and every call's tokens,
cost and latency are logged.

### "Why not a bigger model, or an agent framework?"

A bigger model passed the bars too (`gpt-5.4-mini`) but cost more, so the rule
picked the cheaper one. The value is in the checks, not the model. On
frameworks: the loop is small and explicit (`run()` is a page-kind switch), which
makes every branch testable with a fake model (`tests/fakes.py`) and an HTTP
driver. I'd add a framework if the action set grew past what a switch can hold.

---

## 4. Real-world questions

### "What breaks with real documents?"

- **Scans and handwriting:** refused today (`read_pdf()` in
  [app/agent/documents.py](../app/agent/documents.py) raises on a PDF with no
  text layer). Real use needs OCR, and then the quote check has to tolerate OCR
  errors without becoming loose.
- **Tables:** pdfplumber's text loses column structure. A loss run split
  across pages, or a row that wraps, breaks the "quote the row" check.
- **Vocabulary:** industry words are a fixed list (`INDUSTRY_WORDS`). In docs
  run 5 a "childcare center" packet was classed as "other", and that wrong class
  reached the carriers it was sent to. The broker would see it on review; the
  agent missed it.
- **Generated packets are cleaner than real ones.** The README says so first.

### "How would you onboard a real carrier?"

1. Write its appetite guide as `AppetiteRule`s and its portal as the agent sees
   it; compare with
   [app/carriers/harborline.py](../app/carriers/harborline.py).
2. Run the agent against its test portal, read the learned mapping, and add a
   hand-checked reference mapping
   ([evals/reference_mappings.py](../evals/reference_mappings.py)) so the
   offline PR check covers it.
3. Collect its real portal problems (session length, errors, formats) and add
   them as hazards so the eval exercises them.
4. Start with the broker approving each submission, which is already the rule.

The limit: real carrier portals are only open to appointed brokers, so this
has only been done against fictional ones.

### "How much time does it save a broker?"

I don't claim a number. It needs a by-hand baseline measured by a person on the
same packets. The desk shows agent minutes and minutes from documents to quotes
(`submission_metrics()` and `desk_metrics()` in
[app/agent/outputs.py](../app/agent/outputs.py)), and the README says no time
saved is claimed until `evals/reports/manual-baseline.json` exists.

---

## 5. Known misses, in one place

Say these before you're asked. Each one turned into a rule in code.

| Where | What happened | What changed |
| --- | --- | --- |
| Docs run 1 | Failed the citation bar: a loss run's insured name, "Harbor Roofing", was kept as the source for the industry | A business name no longer counts as evidence of the industry |
| Docs run 2 | Failed again, on the checker: it didn't know "Work is commercial roofing." names the industry | Fixed the checker |
| Docs run 3 | Failed: loss runs' insured names attached as sources for the description | Names never count as evidence of the operations, from any document (`without_names()`) |
| Quotes run 1 (old design) | One mapping call: 11 invented values at carriers | 2-of-3 consensus |
| Quotes run 5 | Two samples put dollars incurred in Lakeside's loss-count box: 9 invented | Code refuses dollars in a count box; prompt line added |
| Quotes run 9 | Two samples sent Prairie "Service business" for businesses that are only "other" to us: 2 invented | "other" goes only to a catch-all option |
| Docs run 5 | "childcare center" classed as "other"; the wrong class reached carriers | Not fixed yet: industry words are a fixed list |
| Bake-off | `gpt-5.4-nano` invented "state licensed" from "Licensed for 6 children" | It failed the bars; `state_licensed` needs the words "state licens..." |
| Owner cases 1 | "2 full time plus my wife helps" recorded as 2 employees instead of asking | Not fixed yet |
| Unfamiliar portal, earlier run of unseen 1 | A decline read from the "Outcome" row, so the carrier's reason was lost | The scorer checks the decline reason and reference number |

Each docs failure was 1 to 3 citations out of more than 1,200. The values were
right; the sources weren't good enough, and in insurance the source is the
point.

Other honest limits:

- **Simulated owners are easier than real people,** and identical runs vary,
  which is why every headline is a range over two runs.
- **E3 runs 2–4 were on `gpt-5-nano`,** which is no longer offered, so they
  can't be reproduced; they stay as history.
- **`gpt-6-luna` has no dated snapshot,** so OpenAI could change it under the
  app. `/healthz` reports the model; the evals would show a change.
- **One business of 50 got no quote** in the E5 runs (49 of 50).
- **The Golden Kitchen quote is valid until 01/13/2027,** before the requested
  effective date of 01/24/2027. `comparison()` only compares limits and
  deductible; it took the advice memo's rule (`quote_flags()` in
  `app/agent/advice.py`) to flag it; the memo's eval is below.

---

## 6. "What would you do next?"

Added this sprint, with what each one's first eval found:

- **The broker memo** (`app/agent/advice.py`, plain rules): coverage gaps,
  quote sanity checks, loss flags and a recommendation.
  [advice-1.json](../evals/reports/advice-1.json): 27 of 27 expected flags
  raised, 0 extra, the recommendation right in 4 of 4 cases. Caveat, from the
  report itself: the expected flags were written by the same author as the
  rules, so it shows the rules do what they say, not that a second broker
  would agree; and 4 cases are too few to generalise. Known gap: no rule asks
  about a kitchen's fire suppression.
- **Owner-chat hard answers**
  ([owner-cases-1.json](../evals/reports/owner-cases-1.json)): 12 answers a
  form gets wrong (delivery through apps vs own drivers, "we used to", BYOB),
  sent to the real chat agent; 11 of 12 passed, $0.0028 of agent cost. The
  miss: "2 full time plus my wife helps" was recorded as 2 employees instead of
  a follow-up question. The simulated owner now runs on `gpt-5.4-nano`
  (`SIM_MODEL` in `app/config.py`), a different model from the agent.
- **The unfamiliar portal** (Bramblecote Mutual; `app/agent/fallback.py`):
  [unseen-1.json](../evals/reports/unseen-1.json), 8 packets in Chromium with
  the real model: 8 of 8 outcomes as the carrier's rules dictate, 7 of 7
  premiums matching its rating, 90 of 90 values as approved, 0 invented, 0
  steps refused, $0.0068. Near miss, from the report's notes: an earlier run
  read one decline from the "Outcome" row instead of the underwriter's note,
  so the broker wouldn't have seen the reason; the scorer now checks it. No
  model step was refused in either run, so the refusal paths are proven by
  `tests/test_fallback.py` with a scripted model, not by the eval.

Built this sprint without an eval of their own: the live run feed (the "run
theatre"), carrier follow-up questions routed to the owner or broker, the
client proposal PDF, and the `/replay` page (one real local run's feed, replayed from a file).

After that, in order:

1. A real job queue for portal runs (section 2, multi-worker).
2. A measured by-hand baseline, so time saved can be claimed honestly.
3. Real-document robustness: OCR with a stricter quote check, and table-aware
   loss-run reading.
4. A larger industry vocabulary, or a reviewed classification step, for the
   "childcare center" kind of miss.
5. Pin a dated model snapshot when one is offered.

---

## 7. Quick file map for pointing at the screen

| Question | File and function |
| --- | --- |
| Where are documents read? | `app/agent/documents.py`: `parse()`, `read_pdf()`, `read_email()` |
| Where is a citation checked? | `app/agent/citations.py`: `find_quote()`, `supports()`, `without_names()` |
| Where are documents merged? | `app/agent/docs_intake.py`: `check()`, `merge()`, `compute_losses()` |
| Where's the owner chat? | `app/agent/owner_chat.py`: `start()`, `reply()`; `app/agent/intake.py`: `handle_message()` |
| Where's the gate? | `app/agent/workflow.py`: `submit_allowed()`, `approval_blockers()`; `app/routes/broker.py`: `approve()`, `submit_to_carriers()` |
| Where's appetite? | `app/agent/appetite.py`: `match()`; `APPETITE` in each `app/carriers/*.py` |
| Where's mapping? | `app/agent/submit.py`: `get_mapping()`, `check_mapping()`, `consensus()`, `build_payload()` |
| Where's the browser loop? | `app/agent/submit_browser.py`: `run()`, `fix_formats()`, `deductible_retry()` |
| Where's the LLM? | `app/llm.py`: `chat()`, `check_budget()`; `app/config.py`: `PRODUCTION_MODEL` |
| Where's the PR check? | `evals/check.py`; `.github/workflows/eval.yml` |
