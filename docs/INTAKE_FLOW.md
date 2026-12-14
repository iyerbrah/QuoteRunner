# How one submission flows through the code

This follows one sample account, **Golden Kitchen**, from the moment the broker
drops in its documents to the quote comparison. Every step names the file and
function that does it, and says whether the model or plain code does the work.

The rule to keep in mind the whole way: **the model reads; code decides.** The
model makes three kinds of forced tool calls (read a document's facts with
quotes, read an owner's answer, name which application field a portal field
wants). Every value that ends up on the application or at a carrier is checked,
merged, computed or filled by Python.

## The running example

The sample packet is in [app/samples/restaurant/](../app/samples/restaurant/)
(listed in [app/samples/samples.json](../app/samples/samples.json) as
"Restaurant, open claims"):

| File | What it says |
| --- | --- |
| `18-golden-kitchen-email.eml` | A forwarded email from the owner: a Thai restaurant in Milford, Montana, nine people on payroll, about $620k revenue, serves beer and wine, has deep fryers, wants $2M per occurrence / $4M aggregate with a $1,000 deductible, renewal on January 24, 2027 |
| `18-golden-kitchen-prior-policy.pdf` | Last year's declarations page: the carrier, policy number, FEIN, mailing address, the same limits and deductible, annual premium $22,140 |
| `18-golden-kitchen-loss-run.pdf` | A loss run with 4 claim rows, some open |

## The path at a glance

```
documents.parse()                 bytes -> text with page offsets            code
docs_intake.extract_packet()      one forced tool call per document          LLM
  check()  + citations.py         quote in the document? value readable?    code
  merge()  + compute_losses()     agreement, conflicts, loss totals          code
owner_chat.start() / reply()      ask the owner only for the gaps            LLM reads, code decides
workflow.approval_blockers()      what stops approval                        code
broker.approve()                  the gate; runs appetite.match()            code
broker.choose_carriers()          the broker overrides appetite              code
broker.submit_to_carriers()       the gate again, at the endpoint            code
submit_browser.submit_all()       one browser per carrier                    code
  submit.get_mapping()            3 mapping samples, majority kept, cached   LLM (names only)
  submit.build_payload()          every value from the approved application  code
outputs.comparison()              quotes against what was requested          code
```

## Step 1: documents in

**Route:** `create_submission()` in [app/routes/broker.py](../app/routes/broker.py)
(`POST /api/submissions`). It takes either a sample id or uploaded files (the
limits on count and size are `MAX_UPLOAD_FILES` and `MAX_UPLOAD_BYTES` in
[app/config.py](../app/config.py)).

**Reading:** `parse()` in [app/agent/documents.py](../app/agent/documents.py)
turns bytes into a `ParsedDocument`: `filename`, `kind`, `text` and
`page_starts`.

- `.pdf` goes through `read_pdf()` (pdfplumber, page by page). It records the
  character offset where each page starts, so a quote found at a given
  character can be shown as "page 2" later (`ParsedDocument.page_of()`).
- A PDF with almost no text is refused with a clear `DocumentError` ("a
  scan?"). Scanned documents are out of scope.
- `.eml` goes through `read_email()` (the standard library's email parser):
  the From/To/Date/Subject headers plus the plain-text body.
- `clean()` normalises line endings and odd spaces but keeps the layout,
  because quotes have to match the text exactly.
- `detect_kind()` decides email / prior policy / loss run in code, from words
  the document uses ("loss run", "declarations", "policy period").

For Golden Kitchen that gives one email, one `prior_policy` and one
`loss_run`. Only the text is stored (the `Document` table in
[app/db.py](../app/db.py)); the uploaded file itself is never kept.

## Step 2: extraction with citations

**Entry point:** `extract_packet()` in
[app/agent/docs_intake.py](../app/agent/docs_intake.py).

1. **One model call per document, in parallel** (`ask_model()`, a thread pool).
   The call is forced to use the tool `record_facts_with_sources`
   (`extraction_tool()`): a list of `facts` (field, value, quote) and, for loss
   runs, a list of `claims` rows (date, description, incurred, status, quote).
   The field names are an enum (`DOC_FIELDS`), so the model can't make up a
   field.
2. **Every fact is checked in code** (`check()`). A fact is dropped, with a
   reason the broker can read, when:
   - the value isn't valid for that field (`validate_any()`): "not a valid value";
   - the quote isn't in the document (`citations.find_quote()`): "quote not
     found in the document". `find_quote()` tries an exact match first, then a
     forgiving one that ignores case, spacing and curly quotes, and returns the
     character span;
   - code can't read the value back out of the quoted words
     (`citations.supports()`): "the quote doesn't state this value".
3. **What `supports()` actually checks**, in
   [app/agent/citations.py](../app/agent/citations.py):
   - numbers: the value must be one of `numbers_in(quote)`, which understands
     "$620k", "$2,000,000", "1.2M" and words like "nine";
   - dates: `dates_in()` reads 01/24/2027, 2027-01-24 and "January 24, 2027";
   - yes/no fields: the quote must contain a keyword for that fact (`KEYWORDS`,
     e.g. "beer" or "wine" for `serves_alcohol`) and the negation must match;
   - state: the two-letter code or the full state name ("Montana");
   - industry and description: the business's **name is removed first**
     (`without_names()`), because "Golden Kitchen" is what the business is
     called, not proof that it is a restaurant. The industry needs a word from
     `INDUSTRY_WORDS` in what's left ("Thai restaurant" does it).
4. **Loss-run rows** are checked the same way: the row's quote must be in the
   document, and the claim's date and dollar amount must both be in the quoted
   row. Open or closed comes from the row's own words, not the model's reading.
5. **A loss run's claim count is never read from the model.** In `check()`, a
   `prior_claims_3yr` fact from a loss run is ignored unless it says zero; the
   count is computed instead (step 3).

Each surviving fact becomes a `Source` (in
[app/agent/workflow.py](../app/agent/workflow.py)) holding the document, page,
character span and the exact quoted words. That's what the review page
highlights.

## Step 3: merging documents, conflicts and loss totals

`merge()` in [app/agent/docs_intake.py](../app/agent/docs_intake.py), all code:

- **Same value from several documents:** one answer with several sources. The
  Golden Kitchen email and dec page both state the limits and the deductible;
  when both are read and agree, the value carries both sources.
- **Different values:** both go into `state.conflicts` as `Candidate`s, and the
  field is left empty. Nothing picks one silently. (The roofing sample is built
  for this: its dec page has last year's headcount.)
- **Loss totals:** `compute_losses()` takes the loss-run rows dated in the 3
  years before the effective date (`three_years_before()`) and computes claims
  in the window, total incurred and open claims. Their source is
  `Source(kind="computed")` with a note saying how. For Golden Kitchen, with an
  effective date of 01/24/2027, 3 of the 4 claim rows fall in the window, and
  2 of those are open.
- Facts for a different industry (say, roof height for a restaurant) are
  dropped.

Back in the route, `record_extraction()` writes one audit event per value,
conflict and dropped fact, and `owner_chat.start()` prepares the owner's chat.

## Step 4: conflicts and gaps go to people

[app/agent/workflow.py](../app/agent/workflow.py) decides what is still open:

- `owner_gaps()`: facts only the owner can give (`PRIORITY` plus the industry
  questions that apply) that are still missing, not unknown and not in conflict.
- `broker_gaps()`: `BROKER_REQUIRED` in
  [app/agent/questions.py](../app/agent/questions.py) (effective date, both
  limits, deductible).
- `derived_status()`: `needs_info` while anything is open, then
  `ready_for_review`.

The broker settles a conflict on the review page through `resolve_conflict()`
(`POST /api/submissions/{id}/conflicts/{field}`) or edits a value through
`edit_field()` (`POST /api/submissions/{id}/fields/{field}`). Edits are
validated, get a `Source(kind="broker")`, are logged, and **withdraw an earlier
approval** (`withdraw_approval()`).

## Step 5: the owner's gap-fill chat

**Link:** `/owner/{token}` (`owner_page()`), with a random token per
submission (`BrokerSubmission.owner_token`). Messages go to
`POST /api/owner/{token}/messages` (`owner_message()`).

[app/agent/owner_chat.py](../app/agent/owner_chat.py) wraps the original intake
chat:

- `start()` pre-fills an `IntakeState` with what the documents already gave,
  so the owner is never asked for those. The **first question is written in
  code** (no model call): a greeting saying how many answers are needed, then
  the question text from `next_question()`.
- `reply()` runs one turn of `handle_message()` from
  [app/agent/intake.py](../app/agent/intake.py), then copies every new or
  changed answer back to the submission with
  `Source(kind="owner", message=N)`, and records "doesn't know" as unknown.

One turn of `handle_message()`:

1. `extract()`: a forced tool call (`record_facts`) on the last question and
   the owner's reply only.
2. `apply_extraction()`, all code: validates every value
   (`validate_field()`), only accepts "I don't know" for the field just asked,
   holds vague numbers in `pending` until the owner confirms them, won't let
   the model overwrite an answer it wasn't asked about, and keeps a text answer
   only if at least half its words are in the owner's message (`grounded()`).
3. `next_reply()`: re-check pending numbers first (written in code), else the
   next question from `next_question()`, phrased by the model in
   `write_question()` (with the fixed wording as a fallback), else a summary
   built in code.

**Golden Kitchen:** the documents covered almost everything. The chat asked 3
things the restaurant questions need and nobody had written down: seats (60),
the share of sales from alcohol (10%), and delivery (no). Each answer shows on
the review page as "Owner chat, message N".

## Step 6: broker review and the approval gate

**Review page:** `review()` at `/submissions/{id}`. `submission_view()` and
`field_view()` build each value with its sources; a document source opens the
text at the highlighted span.

**Approval:** `approve()` (`POST /api/submissions/{id}/approve`):

- refuses with 409 if `approval_blockers()` lists anything (a conflict, a
  missing broker field, a missing owner fact);
- sets `state.approved = True`, status `approved`, logs the event;
- runs appetite (step 7) and stores the result.

**The gate is enforced at the endpoints, not in the UI.**
`submit_allowed()` in [app/agent/workflow.py](../app/agent/workflow.py) is
checked by both `choose_carriers()` and `submit_to_carriers()`; an unapproved
submission gets 409 "A broker has to approve the application first."
`tests/test_broker.py::test_nothing_reaches_a_carrier_before_approval` proves
it.

## Step 7: appetite, in code

`match()` in [app/agent/appetite.py](../app/agent/appetite.py) checks each
carrier's published guide (`APPETITE` in each file under
[app/carriers/](../app/carriers/)). Each `AppetiteRule` names one fact, an
operator and a value, and optionally `when` it applies.

- `send`: every applicable rule passes;
- `skip`: a rule fails; the reason is the carrier's own words plus our fact;
- `unsure`: nothing fails but a needed fact is missing or can't be judged.
  A missing fact is never a skip.

`default_selection()` ticks the `send` carriers. For Golden Kitchen:

| Carrier | Decision | Why |
| --- | --- | --- |
| Harborline Specialty | send | all rules pass |
| Granite Mutual | skip | "At most 1 loss in the past 3 years. (Claims in last 3 years: 3)" |
| Lakeside Commercial | skip | at most 2 losses in the past 3 years |
| Ridgeline Contractors | skip | roofing contractors only |
| Prairie Mutual | skip | Montana isn't in its states, and too many claims |

The broker can override with `choose_carriers()`
(`POST /api/submissions/{id}/carriers`): add a skipped carrier, drop one, or set
`retry_deductible_max`, the highest deductible a retry may use (it can't be
below the requested deductible). Every change is logged.

## Step 8: the portal loop

`submit_to_carriers()` (`POST /api/submissions/{id}/submit`) checks the gate,
marks the submission `submitting`, and starts `run_submission()` in a
background thread. That calls `submit_all()` in
[app/agent/submit_browser.py](../app/agent/submit_browser.py), which runs
`submit_to_carrier()` for each chosen carrier, a few at a time
(`config.PORTAL_PARALLEL`), each in its own browser. Each result is saved as it
arrives (`saved()` inside `run_submission()`).

`run()` is a loop that looks at what page it's on (`page_kind()`) and acts:

| Page | What the agent does |
| --- | --- |
| login | signs in with the demo agency code. A second login means the session expired: it signs in again and records the recovery (up to `MAX_LOGINS`) |
| unavailable (503) | opens the page again and resubmits it (up to `MAX_UNAVAILABLE_RETRIES`) |
| form | reads the fields (`read_form()`), gets the mapping (`get_mapping()`), fills from the application (`build_payload()`), submits |
| form with errors (422) | `fix_formats()`: tries each rejected value once **in another format of the same value** (`reformat()`: date format, commas and dollar signs). Anything else stops with an error |
| confirm | ticks the attestation and submits |
| result | `read_result()` reads status, premium, limits, deductible, exclusions, expiry |

**Field mapping** ([app/agent/submit.py](../app/agent/submit.py)):

- `get_mapping()` hashes the page's fields (`form_hash()`) and reuses a cached
  mapping from the `PortalMapping` table if this exact form was seen before.
- Otherwise `learn_mapping()` asks the model `MAPPING_SAMPLES` (3) times in
  parallel (`ask_for_mapping()`, forced tool `map_fields`). The model sees field
  names, labels, types and options, never a value.
- `check_mapping()` keeps only what code can trust: real fields on both sides,
  no dollars in a plain count box (and no counts in a money box), units from
  the form's own words, "other" only to a catch-all option.
- `consensus()` keeps what a majority of samples agree on. Required fields
  still unmapped get one focused retry.

**Filling:** `build_payload()` takes every value from the approved
`answers` through a fixed transform (`apply_transform()`). A required fact we
don't have makes the result `needs_info` and nothing is sent; a dropdown with no
option for our value makes it `not_offered`.

**The deductible retry:** if a carrier declines and names a higher deductible,
`deductible_retry()` returns it only if it's above the current deductible and
no higher than the broker's `retry_deductible_max`. Then `submit_to_carrier()`
runs once more, and the result says why.

**Golden Kitchen at Harborline:** Harborline's page 2 returns a 503 once (its
`hazards` in [app/carriers/harborline.py](../app/carriers/harborline.py)). The
agent resubmitted the page and went on. The result: **quoted at $8,880**, with
the exclusion "Assault and battery" (Harborline adds it for its restaurant / bar
class), valid until 01/13/2027.

## Step 9: comparison and PDFs

[app/agent/outputs.py](../app/agent/outputs.py):

- `comparison()`: each carrier's answer against the requested limits and
  deductible, sorted quoted first, cheapest first; a cell that differs from the
  request is flagged `lower` or `higher`.
- `comparison_csv()` and `comparison_pdf()`: the same table to take away
  (`/submissions/{id}/compare.csv` and `.pdf`).
- `application_pdf()`: the approved application with each value's source
  (`/submissions/{id}/application.pdf`).
- `submission_metrics()`: agent minutes, minutes from documents to quotes,
  model cost and hit ratio for this submission.

`final_status()` in the route sets `quoted`, `partial`, `declined` or `error`
from the carriers' results.

A broker would also catch, on Golden Kitchen, that the quote is valid until
01/13/2027, before the requested effective date of 01/24/2027. `comparison()`
only flags limits and deductible; the broker's memo (`build_memo()` in
[app/agent/advice.py](../app/agent/advice.py), plain rules, no model) adds the
checks a careful broker makes. On this packet its rules raise: the quote
expiring 11 days before the policy starts, the premium 60% under the expiring
$22,140 with 2 open claims, liquor liability, 3 claims in the 3 years before
the policy starts, and rising losses. The broker dismisses what doesn't apply,
adds a note and signs off; the client proposal PDF needs that sign-off.

## The audit trail

Every step above calls `log_event()` in
[app/agent/workflow.py](../app/agent/workflow.py), which appends a row to the
`Event` table (actor, action, field, old, new, detail, trace id). Rows are only
ever added. The review page shows them in order: received, extracted,
dropped, conflict, answered, edited, approved, matched appetite, submitted, each
carrier's result, submission finished.
