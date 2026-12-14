# QuoteRunner rebuild: a broker-side submission agent

Status: **approved 13 Dec 2026** (with the cheapest-model change). The execution plan is
summarised in the PR description.
Branch: `rebuild/broker-submission-agent`. Date: 13 Dec 2026.

## 1. Why rebuild

Today QuoteRunner is a consumer demo: an owner types one sentence, chats, and
gets three quotes. The agent design is solid (the model reads, code decides;
2-of-3 consensus field mapping; code fills every value), but two things are
weak for an AI-engineer / forward-deployed-engineer story:

1. **The buyer is unclear.** Owners don't buy commercial insurance software;
   brokers, agencies and MGAs do. Their pain is the submission itself:
   re-keying emails, prior policies and loss runs into an application, then
   into every carrier portal.
2. **The numbers are stale.** The published results (1,285/1,285 portal values,
   99.3–99.8% field accuracy) were measured on `gpt-5-nano`, but the code now
   defaults to `gpt-5.4-mini` or the free Nemotron model. Every number on the
   README and `/evals` has to be regenerated on one pinned model.

The rebuild keeps the parts that work and moves the product to where the
money is: **a broker drops in a submission packet, and the agent turns it into
a reviewed, cited application, picks the carriers that will want it, submits it
through their portals, and comes back with comparable quotes.**

## 2. The buyer and the user

| | Who | What they care about |
|---|---|---|
| **Buyer** | Owner or ops lead of a small/mid retail P&C agency, or a small MGA/wholesaler that receives submissions from retail agents | Submissions per account manager per day, hit ratio (quotes per submission), E&O exposure from keying errors |
| **Daily user** | Commercial lines account manager (or CSR) | Not re-typing the same facts into 3–5 portals; not sending a carrier a risk it will decline; a clean comparison to send the client |
| **Secondary user** | The business owner | Answering only the questions the documents didn't cover |

What the agent must never do (same rule as today, now broker-facing): put a
value on an application or a portal that no document or person stated. In
this domain a made-up value is an E&O problem, so **every value carries its
source**, and nothing leaves for a carrier without a broker's approval.

## 3. The workflow

```mermaid
flowchart LR
  P[Packet: email,<br/>prior policy, loss runs] --> X[Extract with<br/>cited source spans]
  X --> G{Gaps or<br/>conflicts?}
  G -->|gaps| O[Owner chat:<br/>asks only what's missing]
  G -->|conflicts| R
  O --> R[Broker review queue:<br/>approve or edit]
  G -->|none| R
  R --> A[Appetite match:<br/>which carriers]
  A --> S[Playwright submission<br/>to each portal]
  S --> Q[Quote comparison +<br/>ACORD 125-style PDF]
  R -.-> T[(Audit trail)]
  S -.-> T
```

A submission moves through these states, and only a broker can move it past
`ready_for_review`:

`intake → needs_info → ready_for_review → approved → submitting → quoted / declined / partial → closed`

## 4. Features

### 4.1 Document intake with cited sources (new)

- **Inputs:** a pasted or uploaded email (`.eml` or text), and text PDFs: a prior
  policy declarations page and carrier loss runs. Limits on the public demo: 3
  files, 2 MB each, text PDFs only (no OCR), and a banner saying not to upload
  real documents.
- **Text first, then the model.** Code extracts text with page and character
  offsets (`pdfplumber` for PDFs, the stdlib `email` package for `.eml`). The
  model gets one document at a time and returns a forced tool call,
  `record_facts_with_sources`, where every fact has a **verbatim quote** from the
  document.
- **Code verifies every citation.** A fact is kept only if (a) its quote is found
  in that document's text (exact, then whitespace-normalised), giving a span
  `(document, page, start, end)`, and (b) the value can be read back out of the
  quote by code (numbers, states, yes/no, dates parsed by the same validators
  the chat uses). A fact that fails either check is dropped and becomes a gap.
  So "no span, no value" is enforced in code, not asked of the model.
- **Conflicts go to the broker, not to a rule that picks one.** If the email says
  12 employees and the prior policy says 10, both values and both spans are
  shown, and the field stays empty until the broker picks one or types a value.
- **Loss runs are computed, not read.** The model extracts each claim row (date,
  type, incurred, status) with its span; code computes claims in the last 3
  years, total incurred and open claims. The model never does the arithmetic.
- **New application fields** (all Pydantic-validated, ACORD 125 sections):
  mailing address, FEIN (fictional), requested effective date, requested
  limits (each occurrence / aggregate), requested deductible, prior carrier,
  expiring premium, expiring policy number, and the loss-run detail above.

### 4.2 Owner chat as the gap-filler (kept, reused)

The existing intake agent stays, with one change: it starts from the extracted
application instead of from empty. It asks only for fields that are still
missing and marked "ask the owner". The broker gets a link to send the owner;
on the demo, the visitor can open that link themselves. Every chat answer
is stored with its source as `owner chat, message N`, so the application has a
source for every value whichever way it arrived.

### 4.3 Broker review queue and audit trail (new)

- **Queue page:** every submission with its state, gaps, conflicts, appetite
  result and age. A submission opens to the application with a source chip on
  each value; clicking it shows the cited span, underlined, in the document.
- **Edit and approve.** The broker can edit any value (the new source becomes
  `broker edit`), resolve conflicts, and approve. Nothing is sent to a carrier
  before approval: the submit endpoint refuses any other state, and a test
  proves it.
- **Audit trail:** an append-only `events` table: who (agent, broker, owner,
  carrier portal), what (extracted, asked, answered, edited, approved,
  submitted, quoted, declined, retried), old and new value, and the trace id.
  Shown as a timeline on each submission.

### 4.4 Appetite matching (new)

- Each carrier publishes an **appetite guide** as data (classes, states,
  revenue band, employee band, loss limits, exclusions such as torch-down or
  pools). Code checks the application against each guide and returns, per
  carrier, `send`, `skip` (with the rule that excluded it) or `unsure` (a fact
  the rule needs is missing).
- The broker sees the result and can override it. The default is to send only
  to `send` and `unsure`.
- **No LLM here.** Appetite rules are what brokers argue about; they must be
  readable and testable. The carriers' real decision logic (on the portal
  side) stays separate and is a little stricter than the published guide, the
  way real carriers are, so appetite matching can be measured against it.
- **Carriers go from 3 to 5** (two new fictional carriers, e.g. a contractors'
  specialist and a small-business BOP writer with narrow states), so choosing
  carriers actually matters.

### 4.5 Submission through harder portals with Playwright (rebuilt)

The portals become what real ones are like. Each carrier gets its own mix:

| Hazard | What the portal does | What the agent does |
|---|---|---|
| Login | Username/password page, session cookie, session expires after N minutes | Logs in with per-carrier demo credentials from config; on an expired session, logs in again and resumes the page it was on |
| Multi-page form | 2–3 steps (applicant → exposures → class questions), Next/Back, fields that appear only for some classes | Reads each page's DOM when it arrives, maps that page's fields, fills, moves on |
| JS validation | Inline errors on blur, formatted inputs (revenue with commas, dates as MM/DD/YYYY), a required "I confirm" checkbox | Fills, reads the inline error text, fixes only formatting it can derive from the form's own hints; never changes a value |
| Declined, then retry | A decline that names a condition ("we can quote with a deductible of at least $2,500") | Retries once, only if the new value is inside a range the broker approved on the review page; otherwise records the decline and the condition for the broker |
| Flaky page | Seeded slow responses and occasional 500s | Bounded retries with backoff, then `error` with the step it failed on |

What stays exactly as it is: **the model maps field names only (never values),
2-of-3 consensus decides each mapping, mappings are cached by a hash of the
page's form, and code fills every value from the approved application.**
Mapping now happens per form page. Playwright runs headless Chromium: one
browser per worker process, one context per submission, at most 2 portals in
parallel on the server.

### 4.6 Outputs (new)

- **ACORD 125-style application PDF.** Our own layout following the ACORD 125
  sections, rendered from an HTML template with Playwright's `page.pdf()` (no
  new PDF dependency). It is labelled "ACORD 125-style": the real ACORD forms
  are copyrighted and licensed, so we don't copy the official form.
- **Quote comparison.** Portals return premium **plus** limits (each occurrence
  / aggregate), deductible, key exclusions and sublimits, and quote expiry. The
  comparison lines them up against what the broker requested and highlights
  lower limits, higher deductibles and exclusions, not only the cheapest
  premium. Downloadable as PDF and CSV. It shows differences; it doesn't
  recommend a carrier.

### 4.7 Business metrics on screen (new)

Shown per submission and as totals on the queue page:

- **Minutes per submission:** agent wall-clock time plus broker review time
  (from review-opened to approved events), against a **manual baseline**.
  The baseline must be measured, not invented: Ram times himself doing 5
  packets by hand (keying the application and each portal), and the timings
  and method are committed as `evals/reports/manual-baseline.json`. The page
  says "measured by the author on the demo portals". (Alternative: a published
  industry figure with its source, if Ram prefers.)
- **Cost per submission:** the sum of that submission's LLM calls from the trace
  table.
- **Carrier hit ratio:** quotes ÷ carriers submitted to, shown next to what the
  "send to every carrier" approach would have scored on the same submissions.

### 4.8 Public `/ops` page (new)

- One row per request: route, status, latency, LLM calls (model, input/output
  tokens, cost, latency), portal steps (carrier, page, duration, retries) and
  the error if any. Filter by submission, by route, errors only.
- **Metadata only:** no prompts, document text or field values on the public
  page, since visitors may paste real data.
- Totals: today's spend against the daily cap, p50/p95 latency, error rate.

### 4.9 State, model, limits (platform)

- **Postgres** (the instance already on the VPS; version to be confirmed over SSH
  before building on it) replaces SQLite. SQLModel stays; the URL comes from
  `DATABASE_URL`. Tests keep running on SQLite in memory, and CI adds one job
  against a Postgres service container, so both are proven.
- **Persistence across reloads:** each visitor gets an anonymous broker
  workspace (an id in an HTTP-only cookie). Submissions, documents, chats,
  events and quotes live in Postgres. Uploaded files are deleted after 7 days;
  extracted text and the audit trail stay.
- **One pinned production model** in `app/config.py` (a snapshot id if OpenAI
  offers one). `/healthz` returns `{"status", "model", "commit"}`, `/evals`
  shows the model each report ran on, and a test fails if the latest committed
  reports were not run on the pinned model. The OpenRouter/Nemotron path is
  removed (see decision 2).
- **Limits that survive restarts and are shared by workers:** the rate limit
  becomes a Postgres fixed-window counter (`INSERT … ON CONFLICT DO UPDATE`),
  per IP and per workspace. The daily $ cap already sums today's LLM calls from
  the database, so it becomes correct across workers once that database is
  shared. A per-submission cap replaces the per-conversation one.

## 5. Eval plan

Every eval runs the same code the site runs, writes a JSON report to
`evals/reports/`, and is shown on `/evals`. Each full eval is run **twice** on
the pinned model so the README shows ranges, as it does today.

| # | Eval | Data | Main metrics (target) |
|---|---|---|---|
| E1 | **Document extraction** | 50 synthetic packets (email + prior policy + loss run), built in code from the existing seeded personas so ground truth is exact. Writing styles vary; some packets have conflicts, stale values or a missing document | Field accuracy (≥ 97%); **invented values (0)**; citations whose span really supports the value, checked by a separate checker (100%); conflicts detected (≥ 95%); claims count and incurred totals exact (100%) |
| E2 | **Gap-fill chat** | The E1 packets' remaining gaps, answered by the existing simulated owner | Accuracy of filled gaps; invented (0); questions asked per packet; finished rate |
| E3 | **Owner chat from scratch** (today's eval, unchanged) | The existing 50 personas | Same metrics as today, regenerated on the pinned model |
| E4 | **Appetite matching** | Every approved E1/E2 application × 5 carriers | Agreement with the carriers' real decisions; wasted submissions avoided; quotes missed (target 0 for `skip`) |
| E5 | **Portal submission (Playwright)** | Every approved application to every carrier it was sent to, with seeded portal hazards on | Values received correct (100%); **invented at carrier (0)**; decisions match carrier rules (100%); hazards recovered (login expiry, validation, retry) |
| E6 | **Business metrics** | E1→E5 end to end, plus the manual baseline | Minutes per submission vs manual; cost per submission; hit ratio vs send-to-all |

The PR check (`evals.check`, no API key) is extended: it replays the latest
packets through extraction **with recorded model outputs**, through appetite
matching, and through the Playwright portals with the reference mappings,
failing on any invented value, wrong value, wrong decision or drift from the
committed reports. Its own tests break the agent on purpose (a citation that
isn't in the document, a retry outside the approved range, revenue not in
thousands) and confirm the check catches each.

## 6. Model choice and cost of the real-model eval runs

### The cheapest model that suffices
`gpt-5-nano`, the model the old numbers came from, is no longer in the model
list for Ram's OpenAI key (checked 13 Dec 2026), so the old results can't be
reproduced. The production model is **the cheapest model that meets every hard
bar** in a bake-off, and the bake-off is committed as
`evals/reports/model-selection.json`.

| Candidate, cheapest first | Price per 1M tokens (in / out) | Source |
|---|---|---|
| `gpt-6-luna`, reasoning `none` | $0.10 / $0.50 | developers.openai.com pricing and model pages, read 13 Dec 2026 |
| `gpt-6-luna`, reasoning `low` | $0.10 / $0.50, plus reasoning tokens | same; on Chat Completions function calling only works with reasoning `none`, so this needs the Responses API |
| `gpt-5.4-mini`, reasoning `low` | $0.75 / $4.50 | `app/config.py` and OpenAI's GPT-5.4 mini launch post |

**Bake-off:** each candidate runs the smoke sets (10 packets for E1 and E2,
10 personas for E3, portal mapping for E5). Hard bars come first: 0 invented
values, 100% verified citations, 100% correct portal values. Then accuracy
targets. The first candidate that passes is pinned. `gpt-6-luna` has no dated
snapshot, so the alias is pinned and the date the reports were run is shown
next to it.

### Cost
**Measured base.** Token counts below come from the `llm_calls` table of the
existing runs 3 and 4 (8 Nov 2026, `gpt-5-nano`, reasoning effort low), averaged:

| Per full 50-persona chat run | Input tokens | Output tokens (incl. reasoning) |
|---|---|---|
| Agent | 768,583 | 244,457 |
| Simulated customer | 277,220 | 59,062 |

E1 (150 extraction calls at about 3.5k in / 1.5k out) and E2 (about half a
chat run) are **estimates**. The bake-off measures them, and the cost is
restated before any full run. The high end doubles output tokens for reasoning.

| | On `gpt-6-luna` | On `gpt-5.4-mini` (fallback) |
|---|---|---|
| One full suite (E1–E6) | $0.58–0.95 | $4.79–7.95 |
| Two full suites | $1.2–1.9 | $9.6–15.9 |
| Bake-off and smoke runs | about $1–2 | about $3 |
| **Total** | **about $2–4** | **about $13–19** |

The eval runner has its own hard spend cap of **$20**.

## 7. Build order (one PR, small commits)

1. Postgres via `DATABASE_URL`, the workspace cookie, the shared rate limit,
   the pinned model on `/healthz`, and the trace table and `/ops` page.
2. The application schema extension, the source/citation model, and the
   audit `events` table.
3. Synthetic packet generator (emails, dec pages, loss runs as PDFs) with ground
   truth, then document extraction with code-verified citations. Then E1.
4. Owner chat starting from the extracted application (gap-fill). E2.
5. Broker review queue, edits, conflict resolution, approval gate.
6. Appetite guides for 5 carriers and the matcher. E4.
7. Portal rebuild (login, steps, JS validation, decline conditions, hazards)
   and the Playwright submission agent on top of the existing mapping code. E5.
8. Quote comparison and the ACORD 125-style PDF.
9. Business metrics, the manual baseline, `/evals` and `/how-it-works` updates.
10. Deploy changes: Playwright's Chromium in `deploy.sh`, `DATABASE_URL` in
    `.env.example`, a migration runbook in `deploy/README.md`, and `CLAUDE.md`
    updated for the new scope and stack (Postgres, Playwright, one model), and
    nginx taking the visitor's IP from Cloudflare's `CF-Connecting-IP` header.
11. Full eval runs (after stating the cost), README with the new numbers,
    `tests/test_readme.py` rewritten to check the new reports, the PR.
12. Browser walkthrough on desktop and mobile.

## 8. Risks

- **Chromium on a shared VPS.** About 300 MB disk and 150–300 MB RAM per
  browser. To check free memory first; capped at 2 parallel portals.
  `playwright install --with-deps chromium` needs `sudo apt`, so Ram runs it once.
- **Postgres on the VPS.** Not yet verified from this session (version, a
  database and user for the app). Step 1 checks it before anything depends on it.
- **Synthetic documents are cleaner than real ones.** Text PDFs only, no scans or
  handwriting. Stated as a limitation, like the simulated customers today.
- **Cloudflare in front of the server (new since Dec 2026).** Every
  `*.ramiyer.tech` name now goes through Cloudflare's proxy, so:
  - SSH must use the server's IP, not `quoterunner.ramiyer.tech`. Today's deploy is
    run by hand on the server, so it isn't affected; any automated deploy reads
    the host from a `DEPLOY_HOST` repo variable, as the portfolio repo does.
  - nginx now sees Cloudflare's addresses, so the per-IP rate limit would put
    many visitors in one bucket. The nginx site gets `real_ip_header
    CF-Connecting-IP` with `set_real_ip_from` for Cloudflare's published ranges.
  - Cloudflare's SSL mode is Full (strict), so the origin keeps a valid
    Let's Encrypt certificate; certbot renewal is checked after the deploy.
- **The VPS plan expires on 8 Jan 2027.** Ram knows. The rebuild should be merged
  and deployed well before then, and the Postgres data is backed up with
  `pg_dump` in the runbook.
- **Scope.** This is a lot for one PR. If time runs short, the cut order is
  the CSV export, then the fifth carrier, then the flaky-page hazard. The
  citation verification, approval gate and pinned-model evals are not cut.

## 9. Decisions for Ram

1. **Production model:** decided: the cheapest model that passes the
   bake-off (section 6).
2. **Drop the OpenRouter / free Nemotron path?** Recommended yes: one pinned
   model is the point, and free-tier models may log prompts.
3. **Manual baseline:** you time 5 manual submissions yourself (recommended, about
   an hour, fully traceable), or a published industry figure with its source?
4. **Eval budget cap:** $20?
5. **5 carriers** instead of 3?
6. **Visual style:** the ramiyer.tech portfolio is live (warm paper/ink base,
   Inter Tight + JetBrains Mono, accent `#0f6b4f`). Adopt it in this rebuild, so
   the new pages are only designed once (recommended), or keep the Jhola look
   and restyle in a follow-up?
