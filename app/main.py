"""FastAPI app: upload/sample runs, SSE live view, dashboard + PO APIs, static UI.

    uvicorn app.main:app --reload
"""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import re
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config, db
from .pipeline import ocr
from .pipeline.runner import STAGES, bus, start_run

SAMPLES = [
    {"file": "happy_path.pdf", "title": "Clean invoice, exact PO", "expect": "APPROVE",
     "desc": "Sharma Office Supplies, PO-2041, everything reconciles"},
    {"file": "split_po_part3.pdf", "title": "Split PO — 3rd invoice", "expect": "HOLD",
     "desc": "Kaveri Logistics, PO-2043 already billed twice, overruns balance"},
    {"file": "near_duplicate.pdf", "title": "Near-duplicate number", "expect": "HOLD",
     "desc": "Bluepeak IT, 'INV1042' vs already-paid 'INV-1042'"},
    {"file": "scanned_no_po.pdf", "title": "Scanned, no PO number", "expect": "HOLD",
     "desc": "Ganga Packaging, image-only PDF, AI infers the PO"},
    {"file": "bad_math.pdf", "title": "Totals don't reconcile", "expect": "REJECT",
     "desc": "Deccan Facility Mgmt, lines ≠ subtotal by ₹10,000"},
    {"file": "unknown_vendor.pdf", "title": "Unapproved vendor", "expect": "REJECT",
     "desc": "Orion Trading Co., not in vendor master"},
    {"file": "credit_note.pdf", "title": "Credit note, not an invoice", "expect": "HOLD", "edge": True,
     "desc": "Sharma, ₹40,120 credit for returned chairs; nothing to pay"},
    {"file": "gstin_mismatch.pdf", "title": "Changed GSTIN & bank", "expect": "HOLD", "edge": True,
     "desc": "Deccan, GSTIN off by one character, new bank account"},
    {"file": "multi_page.pdf", "title": "Two-page invoice", "expect": "APPROVE", "edge": True,
     "desc": "Nimbus Cloud, 30 line items, totals on page 2"},
    {"file": "discount_roundoff.pdf", "title": "Discount & round-off", "expect": "APPROVE", "edge": True,
     "desc": "Ganga, 5% trade discount, ₹0.15 rounded off"},
    {"file": "wrong_vendor_po.pdf", "title": "Someone else's PO", "expect": "HOLD", "edge": True,
     "desc": "Bluepeak quoting PO-2045, issued to Ganga Packaging"},
]
MAX_UPLOAD = 20 * 1024 * 1024


@asynccontextmanager
async def lifespan(_app):
    db.init()
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    if not ocr.available():
        why = config.OCR_DISABLED_REASON or "rapidocr/pypdfium2/OpenCV failed to load"
        print(f"WARNING: local OCR is off ({why}). "
              "Scanned invoices can't be read offline or cross-checked, so they will be HELD.", flush=True)
    print(f"Startup: AI {'on (' + config.MODEL + ')' if config.ai_enabled() else 'OFF - no API key found'}; "
          f"OCR {('on (low-memory mode)' if config.OCR_LOW_MEMORY else 'on') if ocr.available() else 'off'}; memory limit "
          f"{str(config.MEMORY_LIMIT_MB) + ' MB' if config.MEMORY_LIMIT_MB else 'none'}", flush=True)
    yield


app = FastAPI(title="Invoice Decision Engine", lifespan=lifespan)


@app.middleware("http")
async def password_gate(request: Request, call_next):
    """When APP_PASSWORD is set, every page and API needs it (HTTP Basic, any username).
    /api/health stays open so the host's health check works."""
    if not config.APP_PASSWORD or request.url.path == "/api/health":
        return await call_next(request)
    try:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        password = base64.b64decode(token).decode().partition(":")[2] if scheme.lower() == "basic" else ""
    except Exception:
        password = ""
    if secrets.compare_digest(password.encode(), config.APP_PASSWORD.encode()):
        return await call_next(request)
    return Response("Password required", status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="Invoice Desk"'})


@app.get("/api/health")
def health():
    return {"ok": True, "mode": "ai" if config.ai_enabled() else "offline", "model": config.MODEL,
            "ocr": ocr.available(), "ocr_low_memory": ocr.available() and config.OCR_LOW_MEMORY}


@app.get("/api/config")
def get_config():
    return {
        "mode": "ai" if config.ai_enabled() else "offline", "model": config.MODEL,
        "po_tolerance_pct": config.PO_TOLERANCE_PCT, "rounding_tolerance": config.ROUNDING_TOLERANCE,
        "max_invoice_age_days": config.MAX_INVOICE_AGE_DAYS,
        "vendor_match_threshold": config.VENDOR_MATCH_THRESHOLD,
        "confidence_threshold": config.CONFIDENCE_THRESHOLD,
        "critical_fields": config.CRITICAL_FIELDS, "non_critical_fields": config.NON_CRITICAL_FIELDS,
        "stages": [{"key": k, "name": n, "desc": d} for k, n, d in STAGES],
    }


@app.get("/api/samples")
def samples():
    return [s for s in SAMPLES if (config.INVOICE_DIR / s["file"]).exists()]


class SampleReq(BaseModel):
    file: str


@app.post("/api/runs/sample")
def run_sample(req: SampleReq):
    names = {s["file"] for s in SAMPLES}
    if req.file not in names:
        raise HTTPException(404, "Unknown sample")
    path = config.INVOICE_DIR / req.file
    if not path.exists():
        raise HTTPException(404, "Sample file missing — run scripts/generate_data.py")
    return {"run_id": start_run(str(path), req.file)}


@app.post("/api/runs")
async def run_upload(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File too large (20 MB max)")
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "That file is not a PDF")
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", file.filename or "upload.pdf")[:80]
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    path = config.UPLOAD_DIR / f"{uuid.uuid4().hex[:8]}_{safe}"
    path.write_bytes(data)
    return {"run_id": start_run(str(path), safe)}


@app.get("/api/runs")
def runs(decision: str | None = Query(None)):
    return {"runs": db.list_runs(decision), "stats": db.stats()}


@app.get("/api/runs/{run_id}")
def run_detail(run_id: str):
    run = db.get_run(run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    run.pop("file_path", None)
    return run


@app.get("/api/runs/{run_id}/pdf")
def run_pdf(run_id: str):
    run = db.get_run(run_id)
    if not run or not run.get("file_path"):
        raise HTTPException(404, "Run not found")
    return FileResponse(run["file_path"], media_type="application/pdf")


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: str):
    """SSE stream. Live runs stream from the event bus; finished runs (e.g. after a
    server restart) are replayed from the database."""
    if not bus.known(run_id):
        run = db.get_run(run_id)
        if not run:
            raise HTTPException(404, "Run not found")

        async def replay():
            yield _sse({"type": "run", "run_id": run_id, "filename": run["filename"], "mode": run["mode"],
                        "stages": [{"key": k, "name": n, "desc": d} for k, n, d in STAGES]})
            for s in run["stages"]:
                yield _sse({"type": "stage", "idx": s["idx"], "key": s["key"], "status": s["status"],
                            "duration_ms": s["duration_ms"], "summary": s["summary"], "output": s["output"]})
            if run["result"]:
                yield _sse({"type": "decision", "duration_ms": run["duration_ms"], **run["result"]})
            yield _sse({"type": "end"})

        return StreamingResponse(replay(), media_type="text/event-stream")

    async def live():
        offset, idle = 0, 0.0
        while True:
            events, done = bus.read(run_id, offset)
            for e in events:
                yield _sse(e)
            offset += len(events)
            if done and not events:
                break
            idle = 0.0 if events else idle + 0.12
            if idle >= 15:              # heartbeat so proxies don't drop the stream during a slow AI call
                yield ": ping\n\n"
                idle = 0.0
            await asyncio.sleep(0.12)

    return StreamingResponse(live(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, default=str, ensure_ascii=False)}\n\n"


@app.get("/api/pos")
def pos():
    return {"pos": db.purchase_orders(), "vendors": db.vendors()}


@app.post("/api/reset")
def reset():
    db.reset()
    return {"ok": True}


@app.get("/")
def index():
    return FileResponse(config.STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
