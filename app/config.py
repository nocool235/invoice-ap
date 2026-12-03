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
# Peak memory of the whole app while OCR reads one scanned page (measured):
#   full quality (200 DPI, images up to 2000 px, all CPU cores)   ~600 MB
#   low-memory   (150 DPI, images up to 1200 px, one thread)      ~350 MB, same values read
OCR_FULL_MEMORY_MB = 1024   # at or above this limit: full quality
OCR_MIN_MEMORY_MB = 480     # below this: OCR off (it could crash the server)


def _memory_limit_mb() -> int | None:
    """The container's memory limit (Linux cgroups), or None if there isn't one we can read."""
    for f in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = Path(f).read_text().strip()
        except OSError:
            continue
        if raw.isdigit() and int(raw) < 1 << 60:   # 'max' or a huge number means unlimited
            return int(raw) // (1 << 20)
    return None


# OCR_ENABLED=1 / 0 forces it on / off. Unset: on, unless the machine has under ~480 MB.
# OCR_LOW_MEMORY=1 / 0 forces the low-memory settings. Unset: used on machines under 1 GB
# (e.g. Render's free 512 MB plan), so OCR fits instead of crashing the server.
_ocr_env = os.getenv("OCR_ENABLED", "").strip().lower()
_low_env = os.getenv("OCR_LOW_MEMORY", "").strip().lower()
MEMORY_LIMIT_MB = _memory_limit_mb()
if _ocr_env:
    OCR_ENABLED = _ocr_env not in ("0", "false", "no", "off")
    OCR_DISABLED_REASON = "" if OCR_ENABLED else "OCR_ENABLED=0"
else:
    OCR_ENABLED = MEMORY_LIMIT_MB is None or MEMORY_LIMIT_MB >= OCR_MIN_MEMORY_MB
    OCR_DISABLED_REASON = "" if OCR_ENABLED else (
        f"only {MEMORY_LIMIT_MB} MB of memory; OCR needs at least {OCR_MIN_MEMORY_MB} MB")
if _low_env:
    OCR_LOW_MEMORY = _low_env not in ("0", "false", "no", "off")
else:
    OCR_LOW_MEMORY = MEMORY_LIMIT_MB is not None and MEMORY_LIMIT_MB < OCR_FULL_MEMORY_MB
# 200 DPI reads cleaner than 300 on the samples; 150 is the low-memory setting.
OCR_DPI = int(os.getenv("OCR_DPI", "150" if OCR_LOW_MEMORY else "200"))
OCR_MAX_SIDE = 1200 if OCR_LOW_MEMORY else 2000    # RapidOCR shrinks larger page images to this
OCR_THREADS = 1 if OCR_LOW_MEMORY else -1          # -1 = all cores (each thread has its own buffers)
OCR_MAX_PAGES = int(os.getenv("OCR_MAX_PAGES", "3"))
OCR_FIELD_CONFIDENCE = 0.75   # offline OCR+regex fields are below CONFIDENCE_THRESHOLD => always HOLD

# Visual pacing for the live run view (not counted in stage durations).
DEMO_STAGE_DELAY_MS = int(os.getenv("DEMO_STAGE_DELAY_MS", "450"))
