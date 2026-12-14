"""
All settings in one place. Secrets and anything that changes between
laptop and server come from environment variables (or the .env file).
The model, its price and its reasoning setting are pinned here in code:
the eval reports are only meaningful for the model the site really runs.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")  # does nothing if there is no .env file

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

# --- The one production model ------------------------------------------------
# Pinned in code, not in .env, so the site can't quietly drift from the model
# the committed eval reports were measured on (tests/test_model_pin.py checks).
# Chosen as the cheapest model that passed every hard bar of the bake-off:
# evals/reports/model-selection.json.
PRODUCTION_MODEL = "gpt-6-luna"
# How much the model "thinks" before answering: none, low, medium, high.
# gpt-6-luna only calls functions on Chat Completions with reasoning "none".
PRODUCTION_REASONING = "none"

# "agent" serves brokers and owners; "customer_sim" plays an owner in the evals.
# The simulated owner runs on a different model from the agent, so the evals don't
# grade a model against its own phrasing habits. Only the eval runners change these
# (their --model flag), for the bake-off.
SIM_MODEL = "gpt-5.4-nano"
MODELS = {"agent": PRODUCTION_MODEL, "customer_sim": SIM_MODEL}
REASONING_EFFORT = PRODUCTION_REASONING
# Only the model bake-off sets this: one role on a different setting, e.g. {"agent": "low"}.
REASONING_BY_ROLE: dict[str, str] = {}

# --- Prices in USD per 1 million tokens --------------------------------------
# Every model in MODELS must be listed here, or chat() refuses to call it
# (without a price we can't enforce the spend caps).
# Sources: developers.openai.com/api/docs/pricing (Standard tier), read 2026-12-13;
# gpt-5.4-mini from OpenAI's launch post. gpt-5-nano is kept for the old reports;
# it is no longer offered.
PRICES = {
    "gpt-6-luna": {"input": 0.10, "output": 0.50},
    "gpt-5.4-nano": {"input": 0.20, "output": 1.25},
    "gpt-5.4-mini": {"input": 0.75, "output": 4.50},
    "gpt-5-nano": {"input": 0.05, "output": 0.40},
}

# --- Spend caps in USD --------------------------------------------------------
SUBMISSION_COST_CAP_USD = float(os.getenv("SUBMISSION_COST_CAP_USD", os.getenv("SESSION_COST_CAP_USD", "0.05")))
SESSION_COST_CAP_USD = SUBMISSION_COST_CAP_USD   # one name per cost bucket; kept for the chat code
DAILY_COST_CAP_USD = float(os.getenv("DAILY_COST_CAP_USD", "2.00"))
EVAL_COST_CAP_USD = float(os.getenv("EVAL_COST_CAP_USD", "20.00"))  # all eval runs together

# --- Web limits ---------------------------------------------------------------
MAX_MESSAGES_PER_SESSION = int(os.getenv("MAX_MESSAGES_PER_SESSION", "40"))  # owner messages
MAX_MESSAGE_CHARS = 1000
RATE_LIMIT_PER_MINUTE = int(os.getenv("RATE_LIMIT_PER_MINUTE", "20"))         # per IP, and per workspace
MAX_UPLOAD_FILES = 3
MAX_UPLOAD_BYTES = 2 * 1024 * 1024   # each; the files are read and dropped, only their text is kept

# --- Carrier portals -----------------------------------------------------------
# Where the submission agent finds the (fictional) carrier portals. They live in
# this same app, so by default it calls itself like any other website.
PORTAL_BASE_URL = os.getenv("PORTAL_BASE_URL", "http://127.0.0.1:8000")
# Demo logins for the fictional portals. Not secrets: they only open forms in this app.
PORTAL_PASSWORD = os.getenv("PORTAL_PASSWORD", "demo-broker")
PORTAL_PARALLEL = int(os.getenv("PORTAL_PARALLEL", "2"))  # browsers at once (1 vCPU server)
# The portals' deliberate problems (an expiring login, a flaky page, a slow page):
# on in production and the evals; unit tests turn them off where they're not the point.
PORTAL_HAZARDS = os.getenv("PORTAL_HAZARDS", "on") == "on"
QUOTE_VALID_DAYS = 30
# Submissions run in a background thread while the page polls; tests run them inline.
SUBMIT_IN_BACKGROUND = True
PORTAL_AGENCY_CODE = "QR-DEMO"            # the demo agency the agent signs in as
PORTAL_TIMEOUT_MS = int(os.getenv("PORTAL_TIMEOUT_MS", "15000"))
# Optional: a Chromium to use instead of Playwright's own download (e.g. one already on the machine).
CHROMIUM_PATH = os.getenv("CHROMIUM_PATH") or None

# --- Link previews ------------------------------------------------------------
SITE_URL = os.getenv("SITE_URL", "https://quoterunner.ramiyer.tech").rstrip("/")

# --- Storage ------------------------------------------------------------------
# Production: Postgres, e.g. postgresql+psycopg://quoterunner:...@127.0.0.1:5432/quoterunner
# Without DATABASE_URL (laptop, tests): a SQLite file at DB_PATH.
DATABASE_URL = os.getenv("DATABASE_URL") or None
DB_PATH = Path(os.getenv("DB_PATH", ROOT / "data" / "quoterunner.db"))
