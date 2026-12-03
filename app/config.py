"""Central settings. Every business threshold lives here so the rules are
easy to find, explain and change."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

DATA_DIR = ROOT / "data"
INVOICE_DIR = DATA_DIR / "invoices"
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", DATA_DIR / "uploads"))
STATIC_DIR = ROOT / "static"
DB_PATH = Path(os.getenv("DB_PATH", DATA_DIR / "app.db"))
# Optional shared password for the whole site (HTTP Basic auth; any username). Set it when deployed.
APP_PASSWORD = os.getenv("APP_PASSWORD", "").strip()

# --- AI -------------------------------------------------------------------
# Provider: "gemini" or "anthropic". Default: Gemini if GEMINI_API_KEY is set, else Anthropic.
_GEMINI_KEY = (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()
PROVIDER = (os.getenv("LLM_PROVIDER") or ("gemini" if _GEMINI_KEY else "anthropic")).strip().lower()
if PROVIDER == "gemini":
    MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
else:
    MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")
EXTRACTION_EFFORT = os.getenv("EXTRACTION_EFFORT", "medium")


def api_key() -> str | None:
    key = _GEMINI_KEY if PROVIDER == "gemini" else os.getenv("ANTHROPIC_API_KEY", "").strip()
    return key or None


def ai_enabled() -> bool:
    return api_key() is not None and os.getenv("DISABLE_AI", "").lower() not in ("1", "true", "yes")


# --- Business rules (the assumptions listed in the README) ----------------
BASE_CURRENCY = "INR"
ROUNDING_TOLERANCE = 1.0          # currency units allowed for arithmetic rounding
PO_TOLERANCE_PCT = 2.0            # invoice may exceed PO remaining balance by at most this %
MAX_INVOICE_AGE_DAYS = 365        # older invoices are held as stale
VENDOR_MATCH_THRESHOLD = 0.85     # difflib similarity for vendor master match
CONFIDENCE_THRESHOLD = 0.85       # extraction confidence below this => HOLD
PO_SUGGESTION_MIN_CONFIDENCE = 0.6

CRITICAL_FIELDS = ("vendor_name", "invoice_number", "total")          # missing => REJECT
NON_CRITICAL_FIELDS = ("invoice_date", "currency", "subtotal", "line_items")  # missing => HOLD

# --- OCR for scanned PDFs (local; RapidOCR + pypdfium2) -----------------------
OCR_ENABLED = os.getenv("OCR_ENABLED", "1").lower() not in ("0", "false", "no")
OCR_DPI = int(os.getenv("OCR_DPI", "200"))         # 200 reads cleaner than 300 on the samples
OCR_MAX_PAGES = int(os.getenv("OCR_MAX_PAGES", "3"))
OCR_FIELD_CONFIDENCE = 0.75   # offline OCR+regex fields are below CONFIDENCE_THRESHOLD => always HOLD

# Visual pacing for the live run view (not counted in stage durations).
DEMO_STAGE_DELAY_MS = int(os.getenv("DEMO_STAGE_DELAY_MS", "450"))
