"""Orchestrates the 5 stages, persists every stage, and publishes events for the
live run view (Server-Sent Events)."""
from __future__ import annotations

import json
import threading
import time
import traceback
import uuid
from datetime import date

from .. import config, db
from .checks import check
from .decide import ai_explanation, decide, next_steps, reasons, template_explanation
from .extract import extract
from .match import match_po
from .rules import match_vendor, run_rules
from .validate import cross_check, validate

STAGES = [
    ("extract", "Extract", "Read the PDF into structured fields"),
    ("validate", "Validate", "Completeness, arithmetic and date checks"),
    ("match", "Match PO", "Find the purchase order (exact or inferred)"),
    ("rules", "Business rules", "Vendor, PO balance and duplicate controls"),
    ("decide", "Decide", "Approve / hold / reject + explanation"),
]


class EventBus:
    """Append-only event log per run; SSE clients read from an offset, so a
    page refresh mid-run just replays from the start."""

    def __init__(self):
        self._events: dict[str, list[dict]] = {}
        self._done: set[str] = set()
        self._lock = threading.Lock()

    def emit(self, run_id: str, event: dict) -> None:
        with self._lock:
            self._events.setdefault(run_id, []).append(event)

    def finish(self, run_id: str) -> None:
        with self._lock:
            self._done.add(run_id)

    def read(self, run_id: str, offset: int) -> tuple[list[dict], bool]:
        with self._lock:
            return list(self._events.get(run_id, [])[offset:]), run_id in self._done

    def known(self, run_id: str) -> bool:
        with self._lock:
            return run_id in self._events


bus = EventBus()


def start_run(file_path: str, filename: str, background: bool = True) -> str:
    run_id = uuid.uuid4().hex[:10]
    mode = "ai" if config.ai_enabled() else "offline"
    db.create_run(run_id, filename, file_path, mode)
    bus.emit(run_id, {"type": "run", "run_id": run_id, "filename": filename, "mode": mode,
                      "stages": [{"key": k, "name": n, "desc": d} for k, n, d in STAGES]})
    if background:
        threading.Thread(target=_safe_run, args=(run_id, file_path, filename), daemon=True).start()
    else:
        _safe_run(run_id, file_path, filename, pace=False)
    return run_id


def _safe_run(run_id, file_path, filename, pace=True):
    try:
        _run(run_id, file_path, filename, pace)
    except Exception as e:  # last-resort guard: never leave a run hanging
        traceback.print_exc()
        db.finish_run(run_id, {"status": "error", "decision": "HOLD",
                               "explanation": f"Held for review: processing error ({e})."})
        bus.emit(run_id, {"type": "error", "message": str(e)})
    finally:
        bus.emit(run_id, {"type": "end"})
        bus.finish(run_id)


def _run(run_id: str, file_path: str, filename: str, pace: bool) -> None:
    ctx: dict = {"today": date.today()}
    total_ms = 0

    def stage(idx: int, fn):
        nonlocal total_ms
        key, name, _ = STAGES[idx]
        started = db.now_iso()
        bus.emit(run_id, {"type": "stage", "idx": idx, "key": key, "status": "running"})
        db.save_stage(run_id, idx, key, name, "running", started, None, None, None)
        t0 = time.perf_counter()
        try:
            status, summary, output = fn()
        except Exception as e:
            traceback.print_exc()
            status, summary, output = "failed", f"Stage error: {e}", {"error": str(e)}
            ctx.setdefault("system_errors", []).append(check(
                "system_error", f"{name} completed", "fail",
                f"{name} stage raised an error ({e}); routed to manual review.", "hold"))
        ms = int((time.perf_counter() - t0) * 1000)
        total_ms += ms
        db.save_stage(run_id, idx, key, name, status, started, ms, summary, output)
        bus.emit(run_id, {"type": "stage", "idx": idx, "key": key, "status": status, "duration_ms": ms,
                          "summary": summary, "output": json.loads(json.dumps(output, default=str))})
        if pace and config.DEMO_STAGE_DELAY_MS:
            time.sleep(config.DEMO_STAGE_DELAY_MS / 1000)

    def skip(idx: int, why: str):
        key, name, _ = STAGES[idx]
        db.save_stage(run_id, idx, key, name, "skipped", None, 0, why, None)
        bus.emit(run_id, {"type": "stage", "idx": idx, "key": key, "status": "skipped", "summary": why})

    # 1. EXTRACT -----------------------------------------------------------
    def do_extract():
        r = extract(file_path)
        ctx["doc_text"] = r.pop("doc_text", "")   # used by the cross-check; too bulky to store per stage
        ctx["extract"] = r
        ctx["inv"] = r["data"]
        if r["data"] is None:
            return "failed", r["warnings"][-1], r
        d = r["data"]
        src = {"ai": f"{config.PROVIDER.title()} ({config.MODEL})", "pypdf-regex": "pypdf text layer + regex (offline)",
               "ocr-regex": "local OCR + regex (offline)"}[r["method"]]
        nf = d.get("fields_not_found") or []
        summary = (f"{'Scanned' if r['scanned'] else 'Digital'} PDF read by {src}: "
                   f"{len(d.get('line_items') or [])} line item(s)"
                   + (f"; not found: {', '.join(nf)}" if nf else "; all fields found"))
        return ("done" if not r["warnings"] else "warning"), summary, r

    stage(0, do_extract)
    inv = ctx.get("inv")

    if inv is None:
        for i, why in ((1, "Nothing extracted to validate"), (2, "Nothing extracted to match"),
                       (3, "Nothing extracted to check")):
            skip(i, why)
        checks = [check("extraction", "Invoice could be read", "fail",
                        (ctx.get("extract") or {}).get("warnings", ["Extraction failed."])[-1], "hold")]
        checks += ctx.get("system_errors", [])
        ctx["checks_all"] = checks
    else:
        # 2. VALIDATE ------------------------------------------------------
        def do_validate():
            ex = ctx.get("extract") or {}
            cs = validate(inv, ctx["today"], scanned=bool(ex.get("scanned")))
            if ex.get("method") == "ai":  # regex output trivially matches its own source text
                cs.append(cross_check(inv, ctx.get("doc_text", ""), ex.get("text_source")))
            ctx["v_checks"] = cs
            return _status(cs), _summary(cs), {"checks": cs}

        stage(1, do_validate)

        # 3. MATCH PO --------------------------------------------------------
        def do_match():
            vm = match_vendor(inv.get("vendor_name"), db.vendors())
            ctx["vm"] = vm
            m = match_po(inv, vm, db.purchase_orders())
            ctx["match"] = m
            out = dict(m)
            out["vendor_match"] = {"input": inv.get("vendor_name"), "matched": vm["matched"], "score": vm["score"],
                                   "vendor": vm["vendor"] or None,
                                   "closest": (vm["closest"] or {}).get("vendor_name")}
            if m["match_type"] == "exact":
                return "done", f"Exact match: {m['po']['po_number']} — {m['po']['description']}", out
            if m["match_type"] == "inferred":
                return "warning", f"Inferred {m['po']['po_number']} ({m['method']}); needs confirmation", out
            return "warning", m.get("reason") or "No PO match", out

        stage(2, do_match)

        # 4. RULES -----------------------------------------------------------
        def do_rules():
            cs = run_rules(inv, ctx.get("match") or {"match_type": "none"},
                           ctx.get("vm") or {"matched": False, "canonical_name": inv.get("vendor_name")},
                           db.ledger_for_po, db.ledger_for_vendor)
            ctx["r_checks"] = cs
            return _status(cs), _summary(cs), {"checks": cs}

        stage(3, do_rules)
        ctx["checks_all"] = ctx.get("v_checks", []) + ctx.get("r_checks", []) + ctx.get("system_errors", [])

    # 5. DECIDE --------------------------------------------------------------
    def do_decide():
        checks = ctx["checks_all"]
        decision = decide(checks)
        expl = template_explanation(decision, checks, inv, ctx.get("match"))
        source = "template"
        ai = ai_explanation(decision, checks, inv)
        if ai:
            expl, source = ai[0], "ai"
        match = ctx.get("match") or {}
        vm = ctx.get("vm") or {}
        po_no = (match.get("po") or {}).get("po_number")
        vendor = vm.get("canonical_name") or (inv or {}).get("vendor_name")
        movement = None
        if inv is not None:
            movement = db.commit_decision(run_id, vendor or "", inv.get("invoice_number"), po_no,
                                          inv.get("total"), inv.get("invoice_date"), decision)
        result = {
            "decision": decision,
            "explanation": expl,
            "explanation_source": source,
            "template_explanation": expl if source == "template" else template_explanation(decision, checks, inv, match),
            "reasons": reasons(checks, decision),
            "next_steps": next_steps(checks, decision),
            "counts": {s: sum(1 for c in checks if c["status"] == s) for s in ("pass", "fail", "warn", "skip")},
            "checks": checks,
            "po_movement": movement,
        }
        ctx["result"] = result
        return "done", f"{decision} — {len(result['reasons'])} reason(s)", result

    stage(4, do_decide)

    res = ctx["result"]
    match = ctx.get("match") or {}
    vm = ctx.get("vm") or {}
    full = {**res, "invoice": inv, "match_type": match.get("match_type"),
            "extraction_method": (ctx.get("extract") or {}).get("method")}
    db.finish_run(run_id, {
        "status": "done", "decision": res["decision"],
        "vendor": vm.get("canonical_name") or (inv or {}).get("vendor_name"),
        "invoice_number": (inv or {}).get("invoice_number"), "total": (inv or {}).get("total"),
        "currency": (inv or {}).get("currency"), "po_number": (match.get("po") or {}).get("po_number"),
        "match_type": match.get("match_type"), "duration_ms": total_ms, "explanation": res["explanation"],
        "result_json": json.dumps(full, default=str),
    })
    bus.emit(run_id, {"type": "decision", "duration_ms": total_ms, **json.loads(json.dumps(res, default=str))})


def _status(checks: list[dict]) -> str:
    effects = {c["effect"] for c in checks}
    return "failed" if "reject" in effects else "warning" if "hold" in effects else "done"


def _summary(checks: list[dict]) -> str:
    p = sum(c["status"] == "pass" for c in checks)
    f = [c["label"] for c in checks if c["effect"] != "none"]
    return f"{p}/{len(checks)} passed" + (f"; flagged: {', '.join(f)}" if f else "")
