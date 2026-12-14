# QuoteRunner

A broker-side submission agent for small-business commercial insurance. A broker
drops in what arrives for a new account (the client's email, last year's
declarations page, loss runs); the agent extracts a cited ACORD 125-style
application, asks the owner only for the gaps, waits for the broker's approval,
picks carriers by appetite, fills five (fictional) carrier portals in a headless
browser and lines up the quotes.
Built as my portfolio project for AI-engineer / FDE internships at insurance AI
companies. I must be able to explain every line in an interview without AI help.

## Scope
One pipeline only: documents in, broker-approved application, carrier quotes out.
Do not add features beyond the current step. Depth and reliability over breadth.
Out of scope: binding, payments, real carriers, scanned or handwritten documents,
licensed advice.

## Stack
- Python 3.12, FastAPI, Jinja2 templates + a little vanilla JS (no frontend
  framework)
- Pydantic v2 for every schema; Postgres in production (DATABASE_URL, via
  SQLModel; SQLite when it's unset, as in tests) for submissions, the audit
  trail, LLM call logs, traces
- LLM: one module llm.py using the OpenAI SDK and one pinned model
  (config.PRODUCTION_MODEL), the cheapest that passed every hard bar in the
  bake-off (evals/reports/model-selection.json). Forced tool calls only.
- pdfplumber to read text PDFs, fpdf2 to write the PDFs, Playwright (headless
  Chromium) for the carrier portals
- pytest; deployed as a systemd service behind nginx, HTTPS by certbot (no
  Docker)

## Rules
- Plan first, then implement only the agreed plan.
- The agent never invents a value: anything the customer didn't state stays
  empty or gets asked.
- Validation happens in code (Pydantic), never trusted from the model.
- Coverage suggestions and risk flags are plain Python rules, not LLM output.
- Every extracted value carries a source; code keeps it only if the quoted words
  are in the document and code can read the value back out of them.
- Nothing reaches a carrier until a broker approves it; every action is audited.
- Appetite matching is plain Python rules, not LLM output.
- For carrier portals the LLM only maps fields (names, never values); code fills
  every value from the approved application.
- Never invent a number in the README or on the site: every figure comes from a
  committed eval report.
- Every module gets tests; LLM calls are mocked in unit tests.
- Never commit secrets; read them from env.
- After each change, explain what changed and why in plain language, as if to
  a junior engineer.

## Layout
- app/ (FastAPI app: the broker desk at /, /submissions/{id}, the owner link
  /owner/{token}, /evals, /ops, /how-it-works)
- app/agent/ (documents.py and citations.py: extraction with sources;
  intake.py: the owner gap-fill chat; workflow.py: statuses and the approval
  gate; appetite.py; submit.py: field mapping; submit_browser.py: the portal
  loop; outputs.py: PDFs, comparison, metrics)
- app/carriers/ (the 5 fictional carriers: portal pages, appetite guide, private
  rules, portal problems)
- app/routes/portals.py (the carrier portals themselves)
- evals/ (packets, docs_eval E1/E2, run.py E3 chat, appetite_eval E4, quotes.py
  E5, bakeoff.py, check.py: the offline PR check, reports/)
- deploy/ (systemd unit, nginx site and Cloudflare real-IP configs, deploy.sh)
