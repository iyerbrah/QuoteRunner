# QuoteRunner: a broker's agent for small-business submissions

A commercial insurance broker gets a new small-business account as an email, last year's declarations page and a few loss runs. Today someone re-keys all of it into an application, chases the owner for what's missing, then types it again into every carrier's portal and copies the premiums into a spreadsheet.

QuoteRunner does that work **for** the broker, and does it the way a careful broker would: it reads the documents into an ACORD 125-style application **with a source for every value**, asks the owner only for the gaps, waits for the broker's approval, picks carriers by their published appetite, works each carrier's portal in a headless browser (including one it has never seen), checks the quotes that come back, and drafts the broker's memo: what's missing from the coverage, which quote has a problem, what the loss history will cost. The model only reads; code checks every value; nothing leaves without the broker.

[![CI](https://github.com/iyerbrah/QuoteRunner/actions/workflows/ci.yml/badge.svg)](https://github.com/iyerbrah/QuoteRunner/actions/workflows/ci.yml)
[![Eval check](https://github.com/iyerbrah/QuoteRunner/actions/workflows/eval.yml/badge.svg)](https://github.com/iyerbrah/QuoteRunner/actions/workflows/eval.yml)
[![Live site](https://img.shields.io/badge/live-quoterunner.ramiyer.tech-0f6b4f)](https://quoterunner.ramiyer.tech/)
[![License: MIT](https://img.shields.io/badge/license-MIT-c99a12)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776ab)](pyproject.toml)

**[Try it with a sample packet →](https://quoterunner.ramiyer.tech/)** · [Watch it work](https://quoterunner.ramiyer.tech/replay) · [How it's built](https://quoterunner.ramiyer.tech/how-it-works) · [Eval results](https://quoterunner.ramiyer.tech/evals) · Built by [Ram Iyer](https://github.com/iyerbrah)

![The recorded Golden Kitchen run, sped up: documents read with sources, the owner's answers, the broker's approval, six carrier portals worked side by side (one never seen before), and the broker memo](docs/run.gif)

<sub>The recorded Golden Kitchen run from [/replay](https://quoterunner.ramiyer.tech/replay), sped up (14 s, made from the replay: no model calls).</sub>


| The broker desk | Every value with its source | The agent working the portals |
| --- | --- | --- |
| ![The broker desk with three sample packets](docs/home.jpg) | ![The review page: each value shows the document and words it came from](docs/review.jpg) | ![The run theatre: six carriers worked live, including a portal the agent had never seen](docs/quotes.jpg) |

| Quotes side by side, with the broker's memo | A carrier's portal (fictional) | On a phone |
| --- | --- | --- |
| ![The quote comparison and the broker memo](docs/compare.jpg) | ![A multi-page carrier portal](docs/portal.jpg) | ![The owner's questions on a phone, with the delivery answer recorded correctly](docs/mobile.jpg) |

## Highlights

- **A source for every value, checked in code.** The model returns each fact with the words that state it. Code keeps it only if those words are really in the document *and* code can read the same value back out of them. Across 50 generated packets: **99.8%** of values extracted correctly, **0** invented, and **100.0%** of citations support their value, judged by an independent checker.
- **The broker approves before anything leaves.** Values are edited, conflicts between documents are settled and the application is approved on one page; the submit endpoint refuses anything unapproved, and every action is in an append-only audit trail.
- **Carriers picked by appetite, in code.** Plain rules check each carrier's published guide: on the 50 packets, **0** quotes were lost by a skip, and the hit ratio is **75%** against 55% when sending to every carrier.
- **A browser agent for portals with problems.** Headless Chromium signs in, fills multi-page forms, signs in again when a session expires, resubmits after a 503, and retries a declined deductible once, only within the broker's limit. **100.0%** of 2,081 values reached each portal exactly as approved, **0** invented, **126** portal problems recovered. When a carrier needs a fact, the question goes to the owner or the broker and only that carrier is resubmitted: **865 of 865** checks passed across **58** follow-ups (E7).
- **A portal it has never seen.** A sixth carrier, Bramblecote, builds its portal differently on purpose. There the model may pick the next step from a short menu (sign in, fill, choose, tick, press, read the result), and code checks each one against the page before the browser does it; nothing that binds, buys, pays or signs is ever pressed.
- **A broker's memo, written by rules.** Coverage gaps (liquor liability, workers' comp), quote checks (a quote that expires before the policy starts, a premium far below the expiring one, limits cut) and loss-history flags, each with the fact it rests on. The broker edits it and signs off before the client proposal PDF exists.
- **The cheapest model that passes.** Three models ran the same smoke evals cheapest first; `gpt-6-luna` was the cheapest to pass every hard bar, so it's pinned, and the numbers here are all on it.
- **Shipped like a team.** 541 tests with a fake model, an offline eval check in Chromium on every PR, Postgres, per-request traces on a public [/ops](https://quoterunner.ramiyer.tech/ops) page and spend caps, at about **$0.0017** of model cost per submission.

**Stack:** Python 3.12 · FastAPI · Jinja2 + vanilla JS · Pydantic v2 · OpenAI `gpt-6-luna` (forced tool calls) · Postgres (SQLModel) · pdfplumber · fpdf2 · Playwright · pytest · GitHub Actions · nginx + systemd on an Ubuntu VPS

## Watch it work

[/replay](https://quoterunner.ramiyer.tech/replay) plays one submission, Golden Kitchen (a Thai restaurant with open claims), from documents to the broker's sign-off: the cited values, the owner's chat, the approval gate, appetite, all six portals worked side by side (one of them unfamiliar), and the memo's flags. The portal lines are the feed of a real local run on the pinned model, at their real times; the page replays them from a file, so no model is called while you watch.

## How a submission flows

| # | Broker's step | Done by hand | What QuoteRunner does |
| --- | --- | --- | --- |
| 1 | Receive the submission | Read the email, the prior policy, the loss runs | Reads each document (text PDFs, emails) with page and character offsets |
| 2 | Build the application | Re-key 30–60 fields into the agency system | Extracts every fact with its source; flags documents that disagree; computes loss totals from the claim rows |
| 3 | Fill the gaps | Email the client, wait, re-key | Sends the owner a link to a chat that asks only for what's missing |
| 4 | Check it | Eyeball it | Review page: each value opens the document with the cited words underlined; edit, settle conflicts, approve |
| 5 | Pick markets | From memory of each carrier's appetite | Checks every carrier's published guide: send, skip with the rule, or unsure |
| 6 | Submit | Log in to each portal and type it all again | Works every portal in a browser, from the approved application only, live on screen; a carrier's follow-up question goes back to the owner or the broker |
| 7 | Advise | Read every quote against the request and the loss run | Compares premium, limits, deductible, exclusions and expiry; the memo flags gaps and problems and recommends one, for the broker to sign off |
| 8 | Present | Build a proposal for the client | A client proposal PDF, only after the broker's sign-off |

## Architecture

![The pipeline: documents in, cited extraction, owner gap-fill chat, broker approval gate, appetite rules, advice memo, portal agent, quote checks, broker sign-off, client proposal PDF; with the audit trail, LLM call log and traces alongside every step](docs/architecture.svg)

Blue is the agent at work (the model reading, code checking what it read); plain boxes are rules in code; heavy boxes are the broker. The same diagram is on [/how-it-works](https://quoterunner.ramiyer.tech/how-it-works).

```mermaid
flowchart LR
  B[Browser] -->|HTTPS| CF[Cloudflare] --> N[nginx]
  N --> A[FastAPI app<br/>desk, review, owner chat, run theatre, API]
  A -->|read documents, ask the owner,<br/>map portal fields, unfamiliar pages| O[OpenAI<br/>gpt-6-luna]
  A --> W[Headless Chromium] -->|sign in, fill, submit| P[6 carrier portals<br/>fictional, same app]
  A --> D[(Postgres<br/>submissions, audit trail, run steps,<br/>LLM calls, traces)]
  R[evals/reports/*.json] --> E["/evals and /how-it-works"]
```

- **`POST /api/submissions`** starts a submission from a sample packet or up to 3 uploaded files; **`GET /submissions/{id}`** is the review page, and **`/api/submissions/{id}/...`** edits a value, settles a conflict, approves, chooses carriers, submits, answers a carrier's follow-up and edits the memo.
- **`/submissions/{id}/run`** is the run theatre: one lane per carrier, fed by the `run_steps` table as server-sent events (two uvicorn workers, so the feed goes through the database, not memory).
- **`/owner/{token}`** is the owner's gap-filling chat; **`/portals/{carrier}/...`** are five carriers' portals and **`/bramblecote/...`** is the unfamiliar one.
- **`/submissions/{id}/application.pdf`**, **`/compare`** (also `.csv` and `.pdf`) and **`/proposal.pdf`** (after sign-off) are the take-aways.
- **Limits:** 3 files of 2 MB, a rate limit per visitor and per workspace kept in Postgres, and LLM spend caps per submission and per day. Every LLM call is logged with tokens, cost and latency, per request, on [/ops](https://quoterunner.ramiyer.tech/ops) (no field values).

## Key decisions

- **The model reads; code decides.** The model's jobs are forced tool calls: read a document's facts with quotes, read an owner's answer, name which application field each portal field wants, and on an unfamiliar portal page pick one action from a fixed menu. It never writes a value anywhere; code validates, merges, computes and fills.
- **Two checks per citation.** A quote must be found in the document, and code must read the value back out of it. Each eval failure became a rule here: a business name never counts as evidence of what the business does ([evaluation](#documents-e1-extraction-and-e2-gap-fill)).
- **Conflicts go to the broker.** When two documents disagree (a dec page from last year, an email from this week), both values are shown with their sources; nothing picks one silently.
- **An approval gate, enforced at the endpoint.** The submit endpoint checks the status, not the UI, and a test proves an unapproved submission can't reach a carrier.
- **Appetite as data.** Each carrier's published guide is a list of rules with the fact it needs; a rule whose fact is missing says "unsure", never "skip".
- **Consensus mapping, then code fills.** Each portal page is mapped by 3 independent samples; only what most agree on is kept and cached by the form's hash. The browser agent only fixes formats (a date's format, commas) and never changes a value, except one deductible retry inside the broker's approved limit.
- **A bounded fallback for the unknown.** Pages the agent recognises are handled by code. Only on a page it can't place does the model choose a step, and code refuses any step whose element isn't on the page or that would bind, buy, pay or sign; a refused step costs one of a fixed number of steps, after which the agent hands the carrier to the broker.
- **Advice as rules, not prose.** The memo's flags and recommendation are plain Python over the application, the claim rows and the quotes, so every line names the fact it rests on and the same packet always gets the same memo.
- **Evals with exact ground truth.** Packets are generated from seeded businesses, so every field has a known answer, and the independent checker knows the exact words written for each fact.

## Evaluation

All reports are committed in [evals/reports/](evals/reports/) and shown on [/evals](https://quoterunner.ramiyer.tech/evals). Every headline is the latest full run on the final code (14 Dec 2026); earlier runs stay in each history table, so you can see run-to-run variation and what each fix changed.

### Model choice

`python -m evals.bakeoff` ran each candidate on the smoke sets (10 packets, 10 simulated owners, and the portal mappings of the first version of the portals: 3 carriers, one page each), cheapest first, against hard bars: 0 invented values, 100% of citations supported, 100% of portal values right. The rule: pin the cheapest candidate that passes every hard bar.

| Model | $ per 1M tokens in / out | E1 invented | Citations supported | E1 accuracy | Chat accuracy | Portal values | Hard bars | Cost of the smoke sets |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gpt-6-luna` **(pinned)** | $0.10 / $0.50 | 0 | 100.0% | 99.5% | 99.1% | 100.0%, 0 invented | **pass** | $0.054 |
| `gpt-5.4-nano` | $0.20 / $1.25 | 1 | 99.1% | 98.4% | 100.0% | 99.4%, 2 invented | fail | $0.096 |
| `gpt-5.4-mini` | $0.75 / $4.50 | 0 | 100.0% | 97.8% | 100.0% | 100.0%, 0 invented | **pass** | $0.318 |

`gpt-5.4-nano` failed on a real invention: it recorded that a daycare is state-licensed from "Licensed for 6 children." The pin is tested: [tests/test_model_pin.py](tests/test_model_pin.py) fails if `config.PRODUCTION_MODEL` isn't the cheapest model that passed.

### Documents (E1 extraction and E2 gap-fill)

`python -m evals.docs_eval` generates 50 submission packets (130 documents: emails in 4 styles, declarations pages and loss runs as text PDFs, some with planted conflicts and some with facts left out) from seeded businesses, runs the real extraction, then has a simulated owner answer the gap-filling chat. Latest run (2026-12-14, docs run 7):

| Metric | How it's measured | Result | Bar |
| --- | --- | --- | --- |
| Values extracted correctly | Every fact the documents state, against the truth | **99.8%** of 912 | ≥ 97% |
| Invented values | A value for a fact no document states | **0** | 0 |
| Citations supported | The cited words contain the exact text the generator wrote for that fact, checked independently of the agent | **100.0%** of 1,217 | 100% |
| Conflicts flagged | Planted disagreements between documents shown to the broker | **100%** of 11 | ≥ 95% |
| Loss totals | Claims, incurred and open in the last 3 years, computed from the rows | **100%** exact | 100% |
| Final application | After the owner fills the gaps | **99.5%** right, **0** invented, 4.4 owner messages when needed | 0 invented |
| Cost | Extraction + gap-fill per submission (the simulated owner not included) | **$0.0017** | report |

<details>
<summary><b>What each run caught</b></summary>

| Docs run | Change | Extraction | Invented | Citations supported | Final application | All bars |
| --- | --- | --- | --- | --- | --- | --- |
| docs 1 | first full run on gpt-6-luna. **Failed** the citation bar: a loss run's insured name, "Harbor Roofing", was kept as the source for the industry | 99.3% | 0 | 99.9% | 99.5% | fail |
| docs 2 | a business name no longer counts as evidence of the industry. **Failed** again, this time on the checker: it didn't know "Work is commercial roofing." names the industry | 99.6% | 0 | 99.9% | 100.0% | fail |
| docs 3 | checker fixed. **Failed**: loss runs' insured names were attached as sources for the description | 99.0% | 0 | 99.8% | 99.5% | fail |
| docs 4 | names never count as evidence of the operations, from any document | 99.2% | 0 | 100.0% | 99.8% | pass |
| docs 5 | names never count as evidence of the operations, from any document; same code, run again | 99.1% | 0 | 100.0% | 99.5% | pass |
| docs 6 | the prompt now says a renewal date IS the effective date (6 of docs 5's 7 misses were the effective date, every December renewal among them). **Failed** E2: in one owner chat a bare "Yes." to the summary turned an unknown claim count into 0, the owner couldn't mark it unknown there, and "not sure if own drivers or apps" was recorded as apps | 100.0% | 0 | 100.0% | 99.6% | fail |
| docs 7 | fixed in code: a number changed at the summary must be one the owner typed, unknown is allowed there, a detail the owner is unsure of isn't recorded | 99.8% | 0 | 100.0% | 99.5% | pass |

Runs 1–3 each failed on 1 to 3 citations out of more than 1,200, and each was a real lesson: "Harbor Roofing" is what the business is called, not proof of what it does. The values were right; the sources weren't good enough (once, the checker was the one that was wrong), and in insurance the source is the point.

</details>

### The owner chat on its own (E3)

`python -m evals.run` plays 50 simulated owners against the chat the owner link uses, starting from an empty application: each has known facts, 1–2 facts they don't know, and one of 7 speaking styles (terse, rambling, typos, many facts at once, vague numbers, state names spelled out, changing an answer). Run 9, the first full run with the simulated owner on `gpt-5.4-nano`, a different model from the agent (runs 7 and 8 used the agent's own model, which made it easier):

| Metric | Result | Bar |
| --- | --- | --- |
| Field accuracy | **98.8%** | ≥ 95% |
| Invented values | **0** in 50 conversations | 0 |
| Conversations finished | **98%** | ≥ 90% |
| Questions asked | **6.4** on average, instead of a 25-field form | report |
| Cost | **$0.0018** per conversation | report |

<details>
<summary><b>Run history</b></summary>

| Run | Change | Accuracy | Invented | Finished | Avg questions |
| --- | --- | --- | --- | --- | --- |
| run 2 | first full run (gpt-5-nano) | 98.9% | 0 | 78% | 10.8 |
| run 3 | after fixing what the transcripts showed (gpt-5-nano) | 99.8% | 1 | 98% | 6.8 |
| run 4 | same code as run 3, run again (gpt-5-nano) | 99.3% | 0 | 90% | 7.5 |
| run 7 | gpt-6-luna, the pinned model, starting from an empty application | 100.0% | 0 | 100% | 7.7 |
| run 8 | same, run again | 100.0% | 0 | 100% | 7.7 |
| run 9 | the final code; the simulated owner now on `gpt-5.4-nano`, which asked over and over to delete a correct "Industry: daycare" (the one unfinished chat) and once called commercial work "residential, and commercial too" | 98.8% | 0 | 98% | 6.4 |

Runs 2–4 were on `gpt-5-nano`, which is no longer offered, so they can't be reproduced; they stay as history. Runs 5–6 were the bake-off's smoke sets.

</details>

### Choosing carriers (E4)

`python -m evals.appetite_eval` checks the 50 true applications against the 5 carriers' published guides and compares with what each carrier's private rules (stricter, as real ones are) decide. Offline, no model.

| Metric | Result |
| --- | --- |
| Quotes lost by skipping a carrier | **0** |
| Decisions | 112 send, 127 skip, 11 unsure, of 250 |
| Hit ratio | **75%** sending by appetite, 55% sending to every carrier that has the class |
| Submissions | 112 instead of 153, for the same 84 quotes |

### Submitting through the portals (E5)

`python -m evals.quotes` sends the applications from the latest docs run to all 5 portals in headless Chromium, with each portal's problems on: Granite's session expires after page 1, Harborline's page 2 returns a 503 once, Lakeside's page 2 is slow, Ridgeline insists on its money format. The field mappings are learned fresh by the model, and every value each portal **received** is checked against the truth. When a carrier needs a fact nobody stated, the owner "looks it up" and the agent resubmits once (E7 below tests that loop properly). Quotes run 12, on docs run 7's applications:

| Metric | Result | Bar |
| --- | --- | --- |
| Values passed on exactly as the broker approved them | **100.0%** of 2,081 | 100% |
| Values right against the truth | **99.8%**: the 5 other values were wrong or missing on the approved application itself (one daycare filed as "other", an E2 miss: see Known limitations), and the agent passed them on as approved | report |
| Invented values at carriers | **0** across 303 portal submissions | 0 |
| Decisions | **100%** match each carrier's rules applied to the approved application (99.7% applied to the truth: the same daycare) | 100% |
| Portal problems recovered | **126** (sessions, 503s, formats), 0 errors | all |
| Deductible retries | **21**, each within the broker's approved limit | report |
| Businesses with a quote | **50 of 50** | report |
| Speed and cost | **4.15 s** per business in the browser once mapped; mapping learned for **$0.0142** | report |

<details>
<summary><b>Run history</b></summary>

| Quotes run | Design | Values correct | Invented at carriers | Decisions match |
| --- | --- | --- | --- | --- |
| quotes 1 | old design: 3 one-page portals over HTTP, one LLM call per mapping (gpt-5-nano) | 99.1% of 1,285 | 11 | 88% |
| quotes 2 | old design, 3 samples per mapping, keep what most agree on | 100.0% of 1,285 | 0 | 100% |
| quotes 3 | old design, run again | 100.0% of 1,285 | 0 | 100% |
| quotes 4 | 5 multi-page portals in headless Chromium, portal problems on, mappings learned fresh (gpt-6-luna) | 99.8% of 2,039 | 0 | 100% |
| quotes 5 | same code, run again: two of three samples put the dollars incurred in Lakeside's loss-count box | 98.9% of 2,025 | 9 | 95% |
| quotes 6 | code refuses dollars in a count box (and counts in a money box): 0 invented, but the model kept offering dollars, so Lakeside's box stayed empty and it came back "needs info" | 99.9% of 1,555 | 0 | 91% |
| quotes 7 | same code, run again: the model got it right this time | 99.8% of 2,039 | 0 | 100% |
| quotes 8 | the mapping prompt says a plain number box holds a count | 99.8% of 2,039 | 0 | 100% |
| quotes 9 | same code, run again: two samples sent Prairie "Service business" for businesses that are only "other" to us | 99.7% of 2,065 | 2 | 99% |
| quotes 10 | code sends "other" only to a catch-all option ("Other", "General small business") | 99.8% of 2,039 | 0 | 100% |
| quotes 11 | same code, run again | 99.8% of 2,039 | 0 | 100% |
| quotes 12 | the final code, on docs run 7's applications | 99.8% of 2,081 | 0 | 100% |

In the old design a single mapping call sent 11 invented values to carriers (roofers filed as restaurants); keeping only what 2 of 3 samples agree on took it to 0, and that design carried over. Quotes run 5 showed consensus isn't enough on its own: two samples agreed on the same wrong field. The fix is a rule in code, so a wrong mapping can't reach a carrier whatever the model does (run 6: 0 invented, though Lakeside then couldn't quote), plus one line in the prompt so the model gets it right in the first place (run 8). Run 9 found the same kind of slip in a dropdown (our "other" filed as a specific class), fixed the same way.

</details>

### New this sprint

Smaller evals for what the latest sprints added. Each is one run, so read them as a first measurement, not a range.

| Eval | What it measures | Report | Result |
| --- | --- | --- | --- |
| Owner chat, hard answers | 12 owner answers a form gets wrong (delivery through apps vs own drivers, "we used to", BYOB, "my wife helps"), each sent to the real chat agent: the right value recorded, or a follow-up asked when the answer can't settle it | [evals/reports/owner-cases-2.json](evals/reports/owner-cases-2.json) | **12 of 12** passed, **$0.0056** of agent cost for all 12 |
| Broker memo | The memo's flags and recommendation on the three sample packets and the live Golden Kitchen case, with hand-written quotes, against flags a broker would expect; plain rules, no model | [evals/reports/advice-2.json](evals/reports/advice-2.json) | **29 of 29** expected flags raised, **0** extra, recommendation right in **4 of 4** cases |
| Unfamiliar portal | 8 packets through Bramblecote Mutual's portal, which the agent has never seen, in Chromium with the real model choosing each step | [evals/reports/unseen-2.json](evals/reports/unseen-2.json) | **8 of 8** outcomes as Bramblecote's rules dictate, **7 of 7** premiums matching its rating, **90 of 90** values as approved, **0** invented, **0** steps refused, **1** miss, **$0.0068** |
| Carrier follow-ups (E7) | Every carrier that answered "needs info" to an approved application in the 50 packets: the question opened and routed to the owner or the broker, bad answers refused without changing anything, the true answer accepted with a citation, only that carrier resubmitted, its outcome as its rules dictate; scored in code, through the app's API, with the real model mapping the portals | [evals/reports/followups-1.json](evals/reports/followups-1.json) | **58** questions from **21 of 50** businesses, **865 of 865** checks passed, **0** invented after resubmitting, **16** businesses quoted only after a follow-up, **32** asked again for a fact already answered, **$0.0142** |

- **The owner-chat miss, fixed:** in the first run (owner-cases-1, 11 of 12), told "2 full time plus my wife helps", the agent recorded 2 employees instead of asking whether the wife counts. A prompt rule now marks a headcount with someone of unclear status as uncertain, so code holds it and asks. The simulated owner in the E3 runs now plays on `gpt-5.4-nano` (`SIM_MODEL` in [app/config.py](app/config.py)), a different model from the agent, so the agent isn't graded by a copy of itself.
- **The memo's caveat:** the expected flags were written by the same author as the rules, so this checks the rules do what they say, not that a second broker would agree; and 4 cases are too few to say anything about unseen businesses. The kitchen fire-suppression rule (deep fryers or a grease-fire claim: ask about the hood system) was the gap advice-1 named; it was added to the expected flags in the same change as the rule, by the same author.
- **The unfamiliar portal's miss:** the rerun on the final code (unseen-2) read Cedar Cantina's decline from the "Outcome" row ("Not eligible") instead of the underwriter's note, so the broker wouldn't have seen the carrier's reason. unseen-1 read it right; an earlier, overwritten run the same day made the same slip, so it is 1 run in 3. Statuses, premiums and values matched in every run. No model step was refused in any run; the refusal paths (a button that isn't there, anything that binds or pays, the step limit) are covered by [tests/test_fallback.py](tests/test_fallback.py) with a scripted model.
- **The follow-up loop's weakness:** when several carriers ask for the same fact, each question goes to the owner or the broker again, even after the first answer: 32 of the 58 questions asked for something already answered for another carrier. It is published, not fixed. After resubmitting, 99.4% of 701 values equal the true facts; the other 4 are deductibles raised within the broker's $2,500 retry limit. The expected routing was written by the same author as the code.

### Business metrics

Each submission shows its agent minutes, minutes from documents to quotes, model cost and hit ratio, and the desk shows medians. The time a broker saves needs a by-hand baseline measured by a person on the same packets; until `evals/reports/manual-baseline.json` exists, no time saved is claimed.

### The eval check on pull requests

Every pull request runs `python -m evals.check` ([eval.yml](.github/workflows/eval.yml)): the latest docs run's applications through all 5 portals in Chromium with the portal problems on, using hand-written reference mappings instead of the model (no API key), plus the appetite eval. It fails if any invented value would reach a carrier, any value or decision is wrong, a portal problem isn't recovered, a skipped carrier would have quoted, or the numbers drift from the committed report. Its tests break the agent on purpose (revenue not converted to thousands, a blank filled with a typical value, a retry past the broker's limit) and confirm the check catches each.

## Known limitations

- **Generated documents are cleaner than real ones.** Text PDFs and emails only; no scans, handwriting or tables split across pages.
- **The carriers are fictional,** because real carrier portals are only open to appointed brokers. Their portals are built to have real portals' problems, but they're still ours, and the "unfamiliar" one was written by the same person as the agent.
- **Industry words are a fixed list.** In docs runs 5 and 7, whose applications the E5 runs use, a packet whose documents say "childcare center" was classed as "other", and that wrong class reached the carriers it was sent to; the broker sees it on review, but the agent missed it.
- **Simulated owners are easier than real people,** and results vary between identical runs; the numbers above are ranges.
- **Follow-ups repeat themselves.** When two carriers ask for the same fact, the owner or broker is asked twice (32 of 58 follow-up questions in E7); the agent doesn't yet reuse an answer across carriers.
- **The memo is only as good as its rules.** It flags what its rules know about (a few coverage gaps, quote checks and loss patterns); it isn't licensed advice, and a broker signs off on every line.
- **The replay is one run,** recorded locally, with captions written for visitors; it shows what the agent did that time, not an average.
- **One model, `gpt-6-luna`, has no dated snapshot,** so OpenAI could change it; `/healthz` shows the model, and the evals would show a change.
- **It's a demo:** no binding, payments or advice, and uploads are for fictional documents only.

## What's next

- **A measured by-hand baseline,** so the time a broker saves can be claimed from a report instead of guessed.
- **A real job queue for portal runs.** Today a run is a thread in the worker that took the request; a restart cuts it off and the run is marked stale.
- **Messier documents:** scanned PDFs with OCR and a stricter quote check, and loss runs whose tables split across pages.
- **Answer a follow-up once:** reuse an owner's or broker's answer, with its citation, for every carrier that asks for the same fact.
- **More unfamiliar portals in the eval,** so the fallback's numbers rest on more than one carrier's design.
- **Industry classes from a code list** (NAICS or carrier class codes) instead of a fixed set of words.

## Repository tour

| Path | What's there |
| --- | --- |
| [`app/agent/documents.py`](app/agent/documents.py), [`app/agent/citations.py`](app/agent/citations.py), [`app/agent/docs_intake.py`](app/agent/docs_intake.py) | Reading documents, the citation checks, extraction and merging with conflicts |
| [`app/agent/intake.py`](app/agent/intake.py), [`app/agent/owner_chat.py`](app/agent/owner_chat.py), [`app/agent/questions.py`](app/agent/questions.py), [`app/agent/schema.py`](app/agent/schema.py) | The owner chat, the questions, and the ACORD 125-style application validated by Pydantic |
| [`app/agent/workflow.py`](app/agent/workflow.py) | Submission statuses, sources and the approval gate |
| [`app/agent/appetite.py`](app/agent/appetite.py), [`app/carriers/`](app/carriers/) | Appetite matching, and the fictional carriers: portal pages, guides, private rules, portal problems |
| [`app/agent/submit.py`](app/agent/submit.py), [`app/agent/submit_browser.py`](app/agent/submit_browser.py), [`app/agent/fallback.py`](app/agent/fallback.py) | Consensus field mapping, the browser loop that fills, recovers and retries, and the bounded fallback for unfamiliar pages |
| [`app/agent/run_feed.py`](app/agent/run_feed.py), [`app/agent/followups.py`](app/agent/followups.py) | The live run feed, and carrier follow-up questions routed to the owner or the broker |
| [`app/agent/advice.py`](app/agent/advice.py), [`app/agent/proposal.py`](app/agent/proposal.py), [`app/agent/outputs.py`](app/agent/outputs.py) | The broker memo (rules), the client proposal PDF, the application PDF, the quote comparison and the metrics |
| [`app/routes/`](app/routes/), [`app/templates/`](app/templates/), [`app/static/`](app/static/) | The desk, review page, run theatre, owner chat, portals, replay, /evals and /ops |
| [`app/llm.py`](app/llm.py), [`app/config.py`](app/config.py) | The only LLM client (cost per call, spend caps) and the pinned model |
| [`evals/`](evals/) | Packet generator, the evals, the bake-off, reference mappings, the PR check and every report |
| [`docs/`](docs/) | [How one submission flows](docs/INTAKE_FLOW.md), [a tour of the project](docs/PROJECT_WALKTHROUGH.md), [interview questions with honest answers](docs/INTERVIEW_PREP.md), the [design spec](docs/DESIGN.md) |
| [`tests/`](tests/) | 541 tests with a fake model |
| [`deploy/`](deploy/) | systemd unit, nginx configs, deploy script and the server runbook |

## Run locally

You need Python 3.12 or newer, and an OpenAI API key for anything that calls the model.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m playwright install chromium
cp .env.example .env                        # then add OPENAI_API_KEY
.venv/bin/uvicorn app.main:app --reload     # http://localhost:8000 (on another port, set PORTAL_BASE_URL)
```

```bash
.venv/bin/pytest -q                              # all tests, no API key: the model is faked
.venv/bin/python -m evals.check                  # the PR eval check, offline, in Chromium
.venv/bin/python -m evals.docs_eval --limit 5    # 5 packets against the real model
.venv/bin/python -m evals.docs_eval              # all 50 (about $0.0017 each, plus the simulated owner)
.venv/bin/python -m evals.quotes                 # the latest docs run's applications through the portals
```

Without `DATABASE_URL` the app uses a SQLite file in `data/`; set it to a Postgres URL to match production.

## Deploy

The live site runs on an Ubuntu VPS behind Cloudflare and nginx: uvicorn under systemd, Postgres, and Playwright's Chromium. A redeploy is `deploy/deploy.sh`: pull, install, install the browser, restart, health check, stopping at the first failure. Merging to `main` runs the same steps automatically once CI passes: a GitHub Actions job connects as a restricted user whose key can only run a root-owned deploy script, which goes back to the previous commit if the health check fails. [deploy/README.md](deploy/README.md) has the first-time setup.

## License

The code is under the [MIT license](LICENSE). QuoteRunner is a portfolio demo, not an insurance product: it doesn't sell, quote or bind insurance, isn't affiliated with any insurer or broker, and gives no advice. The carriers, businesses and documents are fictional.
