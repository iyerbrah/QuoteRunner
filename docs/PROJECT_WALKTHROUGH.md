# QuoteRunner: a walkthrough of the whole project

For Ram, for "walk me through your project." It covers the problem, the
pipeline, each module and why it exists, the data model, how the LLM is used,
the evals, deploy and tests. Every number here comes from
[README.md](../README.md) or a report in [evals/reports/](../evals/reports/).
For the code path of one submission, step by step, see
[INTAKE_FLOW.md](INTAKE_FLOW.md). For likely questions, see
[INTERVIEW_PREP.md](INTERVIEW_PREP.md).

## The 30-second version

> A commercial insurance broker gets a new small-business account as an email,
> last year's declarations page and a loss run. Today someone re-keys those
> facts into the agency system and then again into every carrier's portal.
> QuoteRunner reads the documents into an ACORD 125-style application with a
> source for every value, asks the business owner only for what's missing,
> waits for the broker to approve, picks carriers by their published appetite,
> fills each carrier's portal in a headless browser and lines the quotes up
> side by side. The model only reads. Code checks every value, and nothing
> leaves without the broker.

## The problem

A broker shopping one small account does the same work several times:

1. Read the email, the prior policy and the loss runs.
2. Type 30 to 60 fields into the agency system.
3. Email the owner for what's missing, wait, type again.
4. Remember which carrier writes what (its appetite).
5. Log in to each carrier's portal and type the same facts again, in that
   carrier's names and formats.
6. Copy premiums into a spreadsheet to compare.

Steps 2, 5 and 6 are re-keying. The risk in automating them is a wrong or
invented value reaching a carrier: in insurance that's a misrepresentation on
an application. So the design question was never "can a model fill forms" but
"how do I make sure every value is one somebody actually stated."

## The pipeline

```
documents -> cited application -> owner fills gaps -> broker approves
          -> appetite picks carriers -> portals filled -> quotes compared
```

| Step | Who does it | Where |
| --- | --- | --- |
| Read documents to text with page offsets | code | `app/agent/documents.py` |
| Extract facts, each with a quote | LLM (forced tool call) | `app/agent/docs_intake.py` |
| Check each quote is in the document and states the value | code | `app/agent/citations.py` |
| Merge documents, flag conflicts, compute loss totals | code | `docs_intake.merge()` |
| Ask the owner for the gaps | LLM reads answers, code decides | `app/agent/owner_chat.py`, `intake.py`, `questions.py` |
| Review, edit, settle conflicts, approve | broker | `app/routes/broker.py`, `app/agent/workflow.py` |
| Pick carriers by appetite | code | `app/agent/appetite.py`, `app/carriers/` |
| Map portal fields | LLM, names only, 3 samples | `app/agent/submit.py` |
| Fill, recover, retry | code | `app/agent/submit_browser.py` |
| Compare quotes, PDFs, metrics | code | `app/agent/outputs.py` |

## The modules, and why each exists

### Reading documents: `app/agent/documents.py`
`parse()` turns an upload into a `ParsedDocument`: text plus the character
offset where each page starts. Offsets exist so a quote can be shown as "page
2" and highlighted in place. Text PDFs go through pdfplumber (`read_pdf()`),
emails through the standard library (`read_email()`). A PDF with no text layer
is refused instead of guessed at. `detect_kind()` labels each document email,
prior policy or loss run from its own words.

### Extraction with sources: `app/agent/docs_intake.py` and `app/agent/citations.py`
One forced tool call per document (`ask_model()`, tool
`record_facts_with_sources`) returns facts and loss-run rows, each with a quote.
Then `check()` keeps a fact only if:

1. the value is valid for the field (Pydantic and the field's question);
2. `citations.find_quote()` finds the quote in the document; and
3. `citations.supports()` can read the same value back out of the quote.

The third check is the one that matters. A quote can exist and still not say
the value. `supports()` parses numbers, dates, states, yes/no words and
industry words itself. Business names are removed before checking industry or
description (`without_names()`), because "Harbor Roofing" is a name, not
evidence of roofing. That rule came straight out of a failed eval run (see
below).

`merge()` folds documents together: the same value gets several sources;
different values become a conflict for the broker. `compute_losses()` counts
claims, incurred and open claims in the 3 years before the effective date from
the loss-run rows. The model never adds anything up.

### The owner chat: `app/agent/intake.py`, `owner_chat.py`, `questions.py`
The intake chat came first in the project and is reused here.
`owner_chat.start()` pre-fills it with what the documents already gave, so the
owner is asked only for the gaps; its first question is written in code.
Each turn (`handle_message()`) is: one forced tool call to read the answer
(`extract()`), code to validate and merge it (`apply_extraction()`), code to
pick the next question (`next_question()`), and a short model call only to
phrase it (`write_question()`). `questions.py` holds every question, its type
and bounds, the industry follow-ups (roofing, daycare, restaurant), and which
fields only the broker sets (`BROKER_REQUIRED`).

### Statuses and the approval gate: `app/agent/workflow.py`
`SubmissionState` is the whole submission: answers, a list of `Source`s per
field, conflicts, unknowns, claims, dropped facts, the owner chat, chosen
carriers, appetite and quotes. `approval_blockers()` says why the broker can't
approve yet. `submit_allowed()` is the gate. `log_event()` appends to the audit
trail. Status names: `intake`, `needs_info`, `ready_for_review`, `approved`,
`submitting`, `quoted`, `declined`, `partial`, `error`.

### The broker's routes: `app/routes/broker.py`
The desk (`queue()`), the review page (`review()`), and the API: create a
submission, edit a field, resolve a conflict, approve, the owner chat, choose
carriers, submit, PDFs and the comparison. `approve()` runs appetite.
`submit_to_carriers()` checks `submit_allowed()` again and starts
`run_submission()` in a background thread.

### Appetite: `app/agent/appetite.py` and `app/carriers/`
Each carrier file (`granite.py`, `harborline.py`, `lakeside.py`, `prairie.py`,
`ridgeline.py`) holds four things: its portal pages and fields, its published
appetite guide (`APPETITE`, a list of `AppetiteRule`s), its private rules
(`decide()`, stricter than the guide, as real carriers' are), and its portal
problems (`hazards`). `appetite.match()` checks the guide's rules against the
approved application: `send`, `skip` with the failing rule in the carrier's
words, or `unsure` when a fact is missing. The broker can override.

### The portals: `app/routes/portals.py`
The five fictional carriers' websites, served by the same app: sign-in,
multi-page forms that save drafts, a review page and a result page. Hazards are
switched on per carrier: Granite's session expires after page 1, Harborline's
page 2 returns a 503 once, Lakeside's page 2 is slow, Ridgeline insists on its
money format.

### Field mapping: `app/agent/submit.py`
For each portal page: read its fields from the HTML (`read_form()`), get a
mapping from the cache by the form's hash (`form_hash()`, `PortalMapping`
table), or learn one: 3 independent model calls (`ask_for_mapping()`), each
checked in code (`check_mapping()`), and only what most agree on kept
(`consensus()`). The model sees field names, labels, types and options, never a
value. `build_payload()` then fills every value from the approved application
through a fixed transform (`apply_transform()`).

### The browser loop: `app/agent/submit_browser.py`
`run()` looks at the page it's on and acts: sign in (again, if the session
expired), resubmit after a 503, fill a form, fix a rejected value's format
only (`fix_formats()`, `reformat()`), tick the confirmation, read the result.
`deductible_retry()` allows one retry with a higher deductible, only within the
broker's approved limit. `PlaywrightDriver` drives headless Chromium;
`HttpDriver` posts the same forms over HTTP for fast unit tests.

### Outputs: `app/agent/outputs.py`
`comparison()` puts each quote against the requested limits and deductible and
flags differences; `comparison_csv()`, `comparison_pdf()` and
`application_pdf()` are the take-aways; `submission_metrics()` and
`desk_metrics()` compute agent minutes, minutes from documents to quotes, model
cost and hit ratio.

### Coverage suggestions and risk flags: `app/agent/rules.py`
`recommend_coverage()` and `risk_flags()` are plain `if` rules, not model
output.

### The rest of the app
- `app/main.py`: wires the routers, the trace-id middleware and `/healthz`
  (database reachable, the pinned model, the running commit).
- `app/web.py`: shared helpers, including the broker workspace cookie
  (`workspace_id()`), so each visitor sees only their submissions.
- `app/limits.py`: rate limits counted in the database, so every server worker
  shares one count.
- `app/tracing.py`: the current request's trace id follows work into threads
  (`run_in_context()`); `log_portal_step()` records each portal step.
- `app/routes/ops.py` (`/ops`) and `app/routes/evals.py` (`/evals`): traces,
  LLM calls and eval reports, public, with no field values.
- `app/templates/` and `app/static/`: Jinja2 pages and a little vanilla JS.

## The data model: `app/db.py`

SQLModel tables. Postgres in production (`DATABASE_URL`), a SQLite file when
it's unset (local runs and tests). `get_engine()` creates missing tables on
first use.

| Table | What a row is |
| --- | --- |
| `BrokerSubmission` | one submission: workspace, status, business name, owner token, the whole `SubmissionState` as JSON |
| `Document` | one document's extracted text and page offsets (the file itself is never kept) |
| `Event` | one audit-trail entry: actor, action, field, old, new, detail, trace id. Append-only |
| `LLMCall` | one model call: purpose, model, tokens, cost, latency, success or error, trace id |
| `Trace` | one web request: route, status code, latency, workspace, submission |
| `PortalStep` | one step of a portal run: carrier, step, time, attempts, ok or error |
| `PortalMapping` | a learned field mapping, keyed by the form's hash |
| `PortalDraft` | a carrier portal's session: pages saved so far, hazards already shown |
| `PortalSubmission` | what a carrier portal received and decided (the evals score against it) |
| `RateLimitHit` | a per-key, per-minute request count |
| `EvalRun`, `EvalConversation` | chat eval runs and their transcripts |

Storing `SubmissionState` as one JSON column keeps the Pydantic model the
single definition of a submission; the tables around it are the things that
need querying (events, calls, traces).

## How the LLM is used: `app/llm.py` and `app/config.py`

- **One module, one function.** Every call goes through `llm.chat()`. It checks
  the spend caps first (`check_budget()`: per submission, per day, and a
  separate cap for evals), calls the OpenAI SDK, works out the cost from the
  token counts (`estimate_cost()` and `config.PRICES`), and logs the call to
  `LLMCall` whether it worked or failed. A model without a price is refused,
  because the caps couldn't be enforced.
- **One pinned model.** `config.PRODUCTION_MODEL` is `gpt-6-luna`, pinned in
  code, not in `.env`, so the site can't drift from the model the reports were
  measured on. `tests/test_model_pin.py` fails if it isn't the cheapest model
  that passed the bake-off.
- **Forced tool calls only** for anything the code reads: `record_facts_with_sources`
  (documents), `record_facts` (owner answers), `map_fields` (portals). The only
  free-text call is phrasing the owner's next question, and code picks what
  that question is.
- **Cost.** About $0.0015 of model cost per submission for extraction and
  gap-fill (README, docs runs 4 and 5).

## Evals: `evals/`

Packets are generated from seeded businesses (`packets.py`, `personas.py`), so
every field has an exact known answer.

| Eval | Command | What it measures | Latest result (README) |
| --- | --- | --- | --- |
| E1/E2 documents | `python -m evals.docs_eval` | extraction, invented values, citations, conflicts, loss totals, then a simulated owner fills the gaps | 99.1%–99.2% of 912 values right, 0 invented, 100.0% of citations supported |
| E3 owner chat | `python -m evals.run` | 50 simulated owners in 7 speaking styles from an empty application | 100.0% field accuracy, 0 invented, 100% finished |
| E4 appetite | `python -m evals.appetite_eval` | appetite decisions against each carrier's private rules, no model | 0 quotes lost by a skip; hit ratio 75% against 55% sending to every carrier |
| E5 quotes | `python -m evals.quotes` | the approved applications through all 5 portals in Chromium, hazards on, mappings learned fresh | 100.0% of 2,039 values as approved, 0 invented, 130 portal problems recovered |
| Bake-off | `python -m evals.bakeoff` | the smoke sets on each candidate model, cheapest first, against hard bars | `gpt-6-luna` cheapest to pass every bar |
| PR check | `python -m evals.check` | E5 offline with hand-written reference mappings (`reference_mappings.py`), plus E4 | runs on every pull request, no API key |

Every headline is two full runs of the same code, so results are ranges. The
history matters as much as the headline: docs runs 1 to 3 failed the citation
bar (names as evidence of industry), and quotes runs 5 and 9 found mapping slips
that consensus alone didn't stop; each became a rule in code.
[INTERVIEW_PREP.md](INTERVIEW_PREP.md) tells those stories.

## Tests: `tests/`

The README gives the current test count. No test calls a real model: `tests/fakes.py` has `FakeLLM`,
which returns scripted extractions and answers the `map_fields` tool with the
reference mapping. Portal tests use `HttpDriver` so they're quick. There's a
test file per module (`test_citations.py`, `test_docs_intake.py`,
`test_appetite.py`, `test_submit_browser.py`, `test_workflow.py` and so on), plus
tests that keep the README in step with the reports (`test_readme.py`) and
check the deploy files (`test_deploy.py`, `test_github_deploy.py`).

## Deploy: `deploy/`

- **Server:** an Ubuntu VPS. uvicorn under systemd
  (`deploy/quoterunner.service`), nginx in front
  (`deploy/nginx-quoterunner.conf`), Cloudflare in front of nginx with its
  real-IP config (`deploy/nginx-cloudflare-realip.conf`), HTTPS from certbot,
  Postgres, and Playwright's Chromium.
- **By hand:** `deploy/deploy.sh` pulls, installs, installs the browser,
  restarts and checks `/healthz`, stopping at the first failure.
- **On merge:** `.github/workflows/deploy.yml` runs after CI passes on `main`.
  It connects as a restricted user whose key can only run a root-owned script
  (`deploy/server/quoterunner-deploy`), which deploys one commit and goes back
  to the previous one if `/healthz` doesn't report the new commit.
- **CI:** `.github/workflows/ci.yml` runs the tests twice, on SQLite and on
  Postgres; `eval.yml` runs `python -m evals.check` in Chromium on every pull
  request.

## Added this sprint

Each of the first three has one eval run so far; treat the numbers as a first
measurement, not a range.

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

## Known limits, said plainly

From the README:

- Generated documents are cleaner than real ones: text PDFs and emails only,
  no scans, handwriting or tables split across pages.
- The carriers are fictional, because real portals are only open to appointed
  brokers.
- Industry words are a fixed list: a "childcare center" packet was classed as
  "other" in docs run 5, and that wrong class reached carriers.
- Simulated owners are easier than real people.
- `gpt-6-luna` has no dated snapshot, so it could change under the app.
- It's a demo: no binding, payments or advice.

## The two-minute version, to practise out loud

1. The problem: brokers re-key one account into many portals; a wrong value is
   a misrepresentation.
2. The idea: the model reads, code decides. Three forced tool calls, every
   value checked in Python.
3. Citations: the quote must be in the document, and code must read the value
   back out of it.
4. People in the loop: the owner fills gaps through a link; the broker settles
   conflicts and approves; the endpoint enforces it.
5. Carriers: appetite rules in code; the model maps portal field names by
   majority of 3 samples; code fills every value and handles sessions, 503s and
   formats.
6. Proof: evals with exact ground truth, two runs each, every failure turned
   into a rule, a PR check that needs no API key.
7. Shipped: Postgres, traces on `/ops`, spend caps, deploy on merge with
   rollback.
