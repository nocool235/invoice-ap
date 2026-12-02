"""SQLite persistence: vendor master, POs, invoice ledger (history), runs, stages."""
from __future__ import annotations

import csv
import json
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime

from . import config

_write_lock = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors (
    vendor_id TEXT PRIMARY KEY, vendor_name TEXT NOT NULL, gstin TEXT,
    state TEXT, payment_terms TEXT, status TEXT
);
CREATE TABLE IF NOT EXISTS purchase_orders (
    po_number TEXT PRIMARY KEY, vendor TEXT NOT NULL, description TEXT,
    amount REAL NOT NULL, remaining_balance REAL NOT NULL, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor TEXT NOT NULL, invoice_number TEXT NOT NULL, normalized_number TEXT NOT NULL,
    po_number TEXT, amount REAL, invoice_date TEXT, status TEXT NOT NULL,
    source TEXT NOT NULL, run_id TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, filename TEXT, file_path TEXT,
    status TEXT NOT NULL, decision TEXT, vendor TEXT, invoice_number TEXT,
    total REAL, currency TEXT, po_number TEXT, match_type TEXT,
    duration_ms INTEGER, explanation TEXT, mode TEXT, result_json TEXT
);
CREATE TABLE IF NOT EXISTS stages (
    run_id TEXT NOT NULL, idx INTEGER NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL,
    status TEXT NOT NULL, started_at TEXT, duration_ms INTEGER, summary TEXT, output_json TEXT,
    PRIMARY KEY (run_id, idx)
);
"""


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@contextmanager
def conn():
    c = sqlite3.connect(config.DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def init() -> None:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _write_lock, conn() as c:
        c.executescript(SCHEMA)
        empty = c.execute("SELECT COUNT(*) FROM purchase_orders").fetchone()[0] == 0
    if empty:
        reset()


def normalize_invoice_number(num: str | None) -> str:
    """'INV-1042', 'inv 1042', 'INV1042' -> 'INV1042'."""
    return "".join(ch for ch in (num or "").upper() if ch.isalnum())


def reset() -> None:
    """Restore the seed state from the CSVs in data/ (used by the Reset button)."""
    with _write_lock, conn() as c:
        c.executescript(
            "DROP TABLE IF EXISTS vendors; DROP TABLE IF EXISTS purchase_orders;"
            "DROP TABLE IF EXISTS ledger; DROP TABLE IF EXISTS runs; DROP TABLE IF EXISTS stages;"
        )
        c.executescript(SCHEMA)
        with open(config.DATA_DIR / "approved_vendors.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                c.execute("INSERT INTO vendors VALUES (?,?,?,?,?,?)",
                          (r["vendor_id"], r["vendor_name"], r["gstin"], r["state"],
                           r["payment_terms"], r["status"]))
        with open(config.DATA_DIR / "purchase_orders.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                c.execute("INSERT INTO purchase_orders VALUES (?,?,?,?,?,?)",
                          (r["po_number"], r["vendor"], r["description"], float(r["amount"]),
                           float(r["remaining_balance"]), r["status"]))
        hist = config.DATA_DIR / "invoice_history.csv"
        if hist.exists():
            with open(hist, encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    c.execute(
                        "INSERT INTO ledger (vendor, invoice_number, normalized_number, po_number, amount,"
                        " invoice_date, status, source, run_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (r["vendor"], r["invoice_number"], normalize_invoice_number(r["invoice_number"]),
                         r["po_number"], float(r["amount"]), r["invoice_date"], r["status"], "seed", None,
                         r["invoice_date"] + "T09:00:00"))
    if config.UPLOAD_DIR.exists():
        shutil.rmtree(config.UPLOAD_DIR, ignore_errors=True)
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


# --- Reads -----------------------------------------------------------------
def vendors() -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM vendors ORDER BY vendor_id")]


def purchase_orders() -> list[dict]:
    with conn() as c:
        pos = [dict(r) for r in c.execute("SELECT * FROM purchase_orders ORDER BY po_number")]
        for po in pos:
            po["invoices"] = [dict(r) for r in c.execute(
                "SELECT invoice_number, amount, invoice_date, status, source, run_id FROM ledger "
                "WHERE po_number=? ORDER BY created_at", (po["po_number"],))]
        return pos


def get_po(po_number: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM purchase_orders WHERE po_number=?", (po_number,)).fetchone()
        return dict(r) if r else None


def ledger_for_vendor(vendor: str) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM ledger WHERE lower(vendor)=lower(?) ORDER BY created_at", (vendor,))]


def ledger_for_po(po_number: str) -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM ledger WHERE po_number=? ORDER BY created_at", (po_number,))]


# --- Writes ----------------------------------------------------------------
def create_run(run_id: str, filename: str, file_path: str, mode: str) -> None:
    with _write_lock, conn() as c:
        c.execute("INSERT INTO runs (id, created_at, filename, file_path, status, mode) VALUES (?,?,?,?,?,?)",
                  (run_id, now_iso(), filename, file_path, "running", mode))


def save_stage(run_id: str, idx: int, key: str, name: str, status: str, started_at: str | None,
               duration_ms: int | None, summary: str | None, output) -> None:
    with _write_lock, conn() as c:
        c.execute("INSERT OR REPLACE INTO stages VALUES (?,?,?,?,?,?,?,?,?)",
                  (run_id, idx, key, name, status, started_at, duration_ms, summary,
                   json.dumps(output, default=str) if output is not None else None))


def finish_run(run_id: str, fields: dict) -> None:
    cols = ", ".join(f"{k}=?" for k in fields)
    with _write_lock, conn() as c:
        c.execute(f"UPDATE runs SET {cols} WHERE id=?", (*fields.values(), run_id))


def commit_decision(run_id: str, vendor: str, invoice_number: str | None, po_number: str | None,
                    amount: float | None, invoice_date: str | None, decision: str) -> dict | None:
    """Record the invoice in the ledger; approved invoices draw down the PO balance.
    Returns the PO balance movement (for display) when one happened."""
    status = {"APPROVE": "approved", "HOLD": "held", "REJECT": "rejected"}[decision]
    movement = None
    with _write_lock, conn() as c:
        if invoice_number:
            # A resubmission replaces any earlier HELD copy of the same invoice (never paid).
            c.execute("UPDATE ledger SET status='superseded' WHERE status='held' AND lower(vendor)=lower(?)"
                      " AND upper(trim(invoice_number))=upper(trim(?))", (vendor, invoice_number))
            c.execute(
                "INSERT INTO ledger (vendor, invoice_number, normalized_number, po_number, amount, invoice_date,"
                " status, source, run_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (vendor, invoice_number, normalize_invoice_number(invoice_number), po_number, amount,
                 invoice_date, status, "run", run_id, now_iso()))
        if decision == "APPROVE" and po_number and amount is not None:
            row = c.execute("SELECT remaining_balance FROM purchase_orders WHERE po_number=?",
                            (po_number,)).fetchone()
            if row:
                before = row[0]
                after = round(before - amount, 2)
                c.execute("UPDATE purchase_orders SET remaining_balance=? WHERE po_number=?",
                          (after, po_number))
                movement = {"po_number": po_number, "before": before, "after": after}
    return movement


# --- Run queries -----------------------------------------------------------
def list_runs(decision: str | None = None) -> list[dict]:
    q = ("SELECT id, created_at, filename, status, decision, vendor, invoice_number, total, currency,"
         " po_number, match_type, duration_ms, mode FROM runs")
    args: tuple = ()
    if decision:
        q += " WHERE decision=?"
        args = (decision.upper(),)
    q += " ORDER BY created_at DESC, rowid DESC"
    with conn() as c:
        return [dict(r) for r in c.execute(q, args)]


def get_run(run_id: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
        if not r:
            return None
        run = dict(r)
        run["result"] = json.loads(run.pop("result_json")) if run.get("result_json") else None
        run["stages"] = []
        for s in c.execute("SELECT * FROM stages WHERE run_id=? ORDER BY idx", (run_id,)):
            s = dict(s)
            s["output"] = json.loads(s.pop("output_json")) if s.get("output_json") else None
            run["stages"].append(s)
        return run


def stats() -> dict:
    with conn() as c:
        rows = c.execute("SELECT decision, COUNT(*), COALESCE(SUM(total),0) FROM runs "
                         "WHERE status='done' GROUP BY decision").fetchall()
        avg = c.execute("SELECT AVG(duration_ms) FROM runs WHERE status='done'").fetchone()[0]
    counts = {"APPROVE": 0, "HOLD": 0, "REJECT": 0}
    value = {"APPROVE": 0.0, "HOLD": 0.0, "REJECT": 0.0}
    for d, n, v in rows:
        if d in counts:
            counts[d], value[d] = n, v
    total = sum(counts.values())
    pct = lambda n: round(100 * n / total, 1) if total else 0.0  # noqa: E731
    return {
        "total": total, "approved": counts["APPROVE"], "held": counts["HOLD"], "rejected": counts["REJECT"],
        "pct_approved": pct(counts["APPROVE"]), "pct_held": pct(counts["HOLD"]),
        "pct_rejected": pct(counts["REJECT"]), "value": value,
        "avg_duration_ms": int(avg) if avg else None,
    }
