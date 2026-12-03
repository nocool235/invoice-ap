"""End-to-end pipeline tests on the real sample PDFs.

* Offline path: the real pypdf + regex extractor.
* AI path: Claude is replaced by a stub returning what the model would return,
  so we test the wiring (inference, verification, explanations) without a key."""
import pytest

from app import config
from app.pipeline import llm, runner
from app.pipeline.schemas import Explanation, FieldConfidence, InvoiceExtraction, LineItem, PoSuggestion

SAMPLES = [("happy_path.pdf", "APPROVE"), ("split_po_part3.pdf", "HOLD"), ("near_duplicate.pdf", "HOLD"),
           ("scanned_no_po.pdf", "HOLD"), ("bad_math.pdf", "REJECT"), ("unknown_vendor.pdf", "REJECT"),
           # edge cases
           ("credit_note.pdf", "HOLD"), ("gstin_mismatch.pdf", "HOLD"), ("multi_page.pdf", "APPROVE"),
           ("discount_roundoff.pdf", "APPROVE"), ("wrong_vendor_po.pdf", "HOLD")]
EDGE_REASON = {"credit_note.pdf": ["document_type"], "gstin_mismatch.pdf": ["vendor_tax_id"],
               "wrong_vendor_po.pdf": ["po_vendor"]}


def run(db, fname):
    rid = runner.start_run(str(config.INVOICE_DIR / fname), fname, background=False)
    return db.get_run(rid)


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setenv("DISABLE_AI", "1")


@pytest.mark.parametrize("fname,expected", SAMPLES)
def test_offline_samples(fresh_db, offline, fname, expected):
    r = run(fresh_db, fname)
    assert r["decision"] == expected
    if fname in EDGE_REASON:   # held for the intended reason, not an extraction accident
        assert [x["id"] for x in r["result"]["reasons"] if x["id"] != "optional_fields"] == EDGE_REASON[fname]


def test_multi_page_reads_every_line_and_draws_down_po(fresh_db, offline):
    r = run(fresh_db, "multi_page.pdf")
    inv = r["result"]["invoice"]
    assert len(inv["line_items"]) == 30 and inv["total"] == 327001.6
    assert fresh_db.get_po("PO-2042")["remaining_balance"] == round(450000 - 327001.6, 2)


def test_credit_note_does_not_touch_po(fresh_db, offline):
    before = fresh_db.get_po("PO-2048")["remaining_balance"]
    run(fresh_db, "credit_note.pdf")
    assert fresh_db.get_po("PO-2048")["remaining_balance"] == before


def test_approval_draws_down_po_and_rerun_is_duplicate(fresh_db, offline):
    first = run(fresh_db, "happy_path.pdf")
    assert first["decision"] == "APPROVE"
    assert fresh_db.get_po("PO-2041")["remaining_balance"] == 150000 - 141600
    second = run(fresh_db, "happy_path.pdf")
    assert second["decision"] == "REJECT"
    assert any(r["id"] == "duplicate" for r in second["result"]["reasons"])
    assert fresh_db.get_po("PO-2041")["remaining_balance"] == 8400   # unchanged by the rejected copy


def test_resubmitted_held_invoice_is_reevaluated_not_rejected(fresh_db, offline):
    first = run(fresh_db, "split_po_part3.pdf")
    assert first["decision"] == "HOLD"                       # over PO-2043's remaining balance
    second = run(fresh_db, "split_po_part3.pdf")             # same invoice again
    assert second["decision"] == "HOLD"                      # re-evaluated, not REJECTED as a duplicate
    assert [r["id"] for r in second["result"]["reasons"]] == ["po_balance"]
    statuses = [e["status"] for e in fresh_db.ledger_for_po("PO-2043") if e["source"] == "run"]
    assert statuses == ["superseded", "held"]                # only the latest submission is live
    # PO amended (balance raised) -> resubmission now approves and draws down the PO
    with fresh_db.conn() as c:
        c.execute("UPDATE purchase_orders SET remaining_balance=130000 WHERE po_number='PO-2043'")
    third = run(fresh_db, "split_po_part3.pdf")
    assert third["decision"] == "APPROVE"
    assert fresh_db.get_po("PO-2043")["remaining_balance"] == 130000 - 123900
    # ...and once approved, a further copy IS an exact duplicate
    assert run(fresh_db, "split_po_part3.pdf")["decision"] == "REJECT"


def test_held_invoice_does_not_draw_down_po(fresh_db, offline):
    run(fresh_db, "split_po_part3.pdf")
    assert fresh_db.get_po("PO-2043")["remaining_balance"] == 110000


def test_every_stage_is_logged(fresh_db, offline):
    r = run(fresh_db, "happy_path.pdf")
    assert [s["key"] for s in r["stages"]] == ["extract", "validate", "match", "rules", "decide"]
    assert all(s["status"] in ("done", "warning", "failed") for s in r["stages"])


# ---------------- AI path with a stubbed model ----------------
SCANNED = InvoiceExtraction(
    vendor_name="GANGA PACKAGING INDUSTRIES", vendor_tax_id="09AAGFG3456N1Z1", invoice_number="GPI-0388",
    invoice_date=None, po_number=None, currency="INR",
    line_items=[LineItem(description="5-ply corrugated box 18x12x12 in", quantity=1000, unit_price=42, line_total=42000),
                LineItem(description="3-ply corrugated box 12x10x8 in", quantity=1400, unit_price=20, line_total=28000)],
    subtotal=70000, tax=12600, total=82600,
    confidence=FieldConfidence(vendor_name=.95, invoice_number=.92, invoice_date=.9, po_number=0, currency=.9,
                               line_items=.9, totals=.93),
    fields_not_found=["po_number"], document_quality="scanned")


def printed_date(fname: str) -> str:
    """The date actually printed on a sample (samples are generated relative to 'today'),
    so stubbed AI output agrees with the document and passes the cross-check."""
    from datetime import date, timedelta
    from app.pipeline import ocr
    from app.pipeline.extract import regex_extract, text_layer
    path = config.INVOICE_DIR / fname
    text = text_layer(path).strip() or ((ocr.ocr_pdf(path) or {}).get("text") or "")
    return regex_extract(text)["invoice_date"] if text else (date.today() - timedelta(days=5)).isoformat()


def stub_llm(monkeypatch, suggestion: PoSuggestion, extraction=SCANNED, fname="scanned_no_po.pdf"):
    extraction = extraction.model_copy(update={"invoice_date": printed_date(fname)})
    calls = []

    def fake_parse(output_format, system, content, effort="medium", max_tokens=16000):
        calls.append(output_format.__name__)
        meta = {"model": "stub", "latency_ms": 1, "input_tokens": 1, "output_tokens": 1}
        if output_format is InvoiceExtraction:
            return extraction, meta
        if output_format is PoSuggestion:
            return suggestion, meta
        if output_format is Explanation:
            return Explanation(summary="Held for review: stub explanation."), meta
        raise AssertionError(output_format)

    monkeypatch.setattr(config, "ai_enabled", lambda: True)
    monkeypatch.setattr(llm, "parse", fake_parse)
    return calls


def test_ai_scanned_invoice_infers_po_and_holds(fresh_db, monkeypatch):
    calls = stub_llm(monkeypatch, PoSuggestion(po_number="PO-2045", confidence=0.88,
                                               reasoning="Corrugated boxes match PO-2045."))
    r = run(fresh_db, "scanned_no_po.pdf")
    assert r["decision"] == "HOLD"
    assert r["match_type"] == "inferred" and r["po_number"] == "PO-2045"
    assert [x["id"] for x in r["result"]["reasons"]] == ["po_match"]
    assert r["result"]["explanation_source"] == "ai"
    assert calls == ["InvoiceExtraction", "PoSuggestion", "Explanation"]


needs_ocr = pytest.mark.skipif(not __import__("app.pipeline.ocr", fromlist=["x"]).available(),
                               reason="local OCR not installed")


@needs_ocr
def test_offline_scan_is_read_by_ocr_and_held(fresh_db, offline):
    r = run(fresh_db, "scanned_no_po.pdf")
    ex = r["stages"][0]["output"]
    assert ex["method"] == "ocr-regex" and ex["text_source"] == "ocr"
    inv = r["result"]["invoice"]
    assert (inv["invoice_number"], inv["vendor_tax_id"], inv["total"]) == ("GPI-0388", "09AAGFG3456N1Z1", 82600)
    assert r["decision"] == "HOLD"
    assert "confidence" in [x["id"] for x in r["result"]["reasons"]]   # OCR+regex is always verified by a human


@needs_ocr
def test_ai_value_not_on_scanned_page_is_held(fresh_db, monkeypatch):
    stub_llm(monkeypatch, PoSuggestion(po_number="PO-2045", confidence=0.88, reasoning="boxes"),
             extraction=SCANNED.model_copy(update={"total": 86200, "tax": 16200}))   # misread 82,600
    r = run(fresh_db, "scanned_no_po.pdf")
    cc = [c for c in r["result"]["checks"] if c["id"] == "cross_check"][0]
    assert cc["effect"] == "hold" and cc["data"]["source"] == "ocr" and "86,200" in cc["detail"]


def test_ai_cannot_fix_the_arithmetic_to_get_paid(fresh_db, monkeypatch):
    # bad_math.pdf: printed lines sum to 1,85,500 but the subtotal says 1,95,500. An AI that
    # quietly bumps line 1 by 10,000 makes every arithmetic check pass; the cross-check must
    # still catch it because 1,55,000 is not printed anywhere.
    from app.pipeline.extract import regex_extract, text_layer
    printed = regex_extract(text_layer(config.INVOICE_DIR / "bad_math.pdf"))
    lines = [dict(li) for li in printed["line_items"]]
    lines[0].update(quantity=1, unit_price=lines[0]["line_total"] + 10000, line_total=lines[0]["line_total"] + 10000)
    fixed = InvoiceExtraction(**{k: printed[k] for k in ("vendor_name", "vendor_tax_id", "invoice_number",
                                                         "po_number", "subtotal", "tax", "total")},
                              currency=None, line_items=lines, document_quality="digital",
                              confidence=FieldConfidence(vendor_name=1, invoice_number=1, invoice_date=1, po_number=1,
                                                         currency=1, line_items=1, totals=1))
    stub_llm(monkeypatch, PoSuggestion(po_number=None, confidence=0, reasoning="-"), extraction=fixed, fname="bad_math.pdf")
    r = run(fresh_db, "bad_math.pdf")
    checks = {c["id"]: c for c in r["result"]["checks"]}
    assert checks["lines_vs_subtotal"]["status"] == "pass"            # the arithmetic now "works"...
    assert checks["cross_check"]["effect"] == "hold" and "line 1 amount" in checks["cross_check"]["detail"]
    assert r["decision"] != "APPROVE"


def test_ai_invented_currency_on_digital_pdf_is_held(fresh_db, monkeypatch):
    # bad_math.pdf prints no currency at all; an AI that "fills in" INR is caught via the text layer
    bad = InvoiceExtraction(
        vendor_name="Deccan Facility Management Pvt Ltd", vendor_tax_id=None, invoice_number="DFM/INV/2211",
        po_number="PO-2047", currency="INR", subtotal=195500, tax=35190, total=230690,
        line_items=[LineItem(description="x", quantity=1, unit_price=185500, line_total=185500)],
        confidence=FieldConfidence(vendor_name=1, invoice_number=1, invoice_date=1, po_number=1, currency=1,
                                   line_items=1, totals=1), document_quality="digital")
    stub_llm(monkeypatch, PoSuggestion(po_number=None, confidence=0, reasoning="-"), extraction=bad, fname="bad_math.pdf")
    r = run(fresh_db, "bad_math.pdf")
    cc = [c for c in r["result"]["checks"] if c["id"] == "cross_check"][0]
    assert cc["effect"] == "hold" and "currency INR" in cc["detail"] and cc["data"]["source"] == "text-layer"


def test_ai_suggestion_that_breaks_rules_is_refused(fresh_db, monkeypatch):
    # PO-2046 has ₹40,000 left; the invoice is ₹82,600 -> verification must refuse it
    stub_llm(monkeypatch, PoSuggestion(po_number="PO-2046", confidence=0.9, reasoning="wrong on purpose"))
    r = run(fresh_db, "scanned_no_po.pdf")
    assert r["decision"] == "HOLD" and r["match_type"] == "none"
    match_stage = [s for s in r["stages"] if s["key"] == "match"][0]["output"]
    assert not all(v["ok"] for v in match_stage["verification"])


def test_ai_hallucinated_po_is_refused(fresh_db, monkeypatch):
    stub_llm(monkeypatch, PoSuggestion(po_number="PO-9999", confidence=0.99, reasoning="made up"))
    r = run(fresh_db, "scanned_no_po.pdf")
    assert r["match_type"] == "none" and r["decision"] == "HOLD"


def test_ai_failure_falls_back_to_text_layer(fresh_db, monkeypatch):
    def boom(*a, **k):
        raise llm.LLMError("simulated outage")
    monkeypatch.setattr(config, "ai_enabled", lambda: True)
    monkeypatch.setattr(llm, "parse", boom)
    r = run(fresh_db, "happy_path.pdf")
    assert r["decision"] == "APPROVE"
    assert "simulated outage" in r["stages"][0]["output"]["warnings"][0]
