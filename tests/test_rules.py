"""Unit tests for the deterministic decision logic (no DB, no AI)."""
from datetime import date

import pytest

from app.pipeline.decide import decide
from app.pipeline.match import normalize_po
from app.pipeline.rules import (check_duplicate, check_po, match_vendor, normalize_vendor,
                                vendor_similarity)
from app.pipeline.validate import validate
from app.db import normalize_invoice_number

TODAY = date(2026, 12, 2)
VENDORS = [
    {"vendor_id": "V001", "vendor_name": "ACME Corporation", "gstin": "07AABCS1234F1Z5", "status": "active"},
    {"vendor_id": "V002", "vendor_name": "Kaveri Logistics LLP", "gstin": "33AAKFK2345L1Z8", "status": "active"},
    {"vendor_id": "V009", "vendor_name": "Dormant Traders Pvt Ltd", "gstin": "", "status": "inactive"},
]


def inv(**kw):
    base = dict(vendor_name="Kaveri Logistics LLP", vendor_tax_id="33AAKFK2345L1Z8", invoice_number="KL/1",
                invoice_date="2026-11-28", po_number="PO-2043", currency="INR",
                line_items=[dict(description="Freight", quantity=2, unit_price=500, line_total=1000)],
                subtotal=1000, tax=180, total=1180,
                confidence=dict(vendor_name=.98, invoice_number=.98, invoice_date=.97, po_number=.97,
                                currency=.95, line_items=.96, totals=.98))
    base.update(kw)
    return base


def effects(checks):
    return {c["id"]: c["effect"] for c in checks}


# ---------------- vendor matching ----------------
@pytest.mark.parametrize("a,b", [("Acme Corp", "ACME Corporation"), ("Kaveri Logistics", "KAVERI LOGISTICS LLP"),
                                 ("Sharma Office Supplies Pvt. Ltd.", "Sharma Office Supplies Private Limited")])
def test_vendor_fuzzy_equivalents(a, b):
    assert vendor_similarity(a, b) >= 0.85


def test_vendor_normalization_strips_legal_suffixes():
    assert normalize_vendor("ACME Corporation") == normalize_vendor("Acme Corp.") == "acme"


def test_unknown_vendor_not_matched():
    vm = match_vendor("Orion Trading Co.", VENDORS)
    assert not vm["matched"] and vm["score"] < 0.85


def test_inactive_vendor_not_matched():
    assert not match_vendor("Dormant Traders", VENDORS)["matched"]


# ---------------- validation ----------------
def test_clean_invoice_passes_validation():
    assert all(c["effect"] == "none" for c in validate(inv(), TODAY))


def test_lines_not_adding_up_rejects():
    e = effects(validate(inv(subtotal=1100, tax=198, total=1298), TODAY))
    assert e["lines_vs_subtotal"] == "reject"


def test_line_qty_times_price_mismatch_rejects():
    bad = [dict(description="x", quantity=3, unit_price=500, line_total=1000)]
    assert effects(validate(inv(line_items=bad), TODAY))["line_math"] == "reject"


def test_total_not_reconciling_rejects():
    assert effects(validate(inv(total=1250), TODAY))["total_reconciles"] == "reject"


def test_rounding_within_one_unit_passes():
    assert effects(validate(inv(total=1180.6), TODAY))["total_reconciles"] == "none"


@pytest.mark.parametrize("field", ["vendor_name", "invoice_number", "total"])
def test_missing_critical_field_rejects(field):
    assert effects(validate(inv(**{field: None}), TODAY))["required_fields"] == "reject"


def test_missing_non_critical_field_holds():
    assert effects(validate(inv(invoice_date=None), TODAY))["optional_fields"] == "hold"


def test_future_dated_invoice_holds():
    assert effects(validate(inv(invoice_date="2027-01-15"), TODAY))["invoice_date"] == "hold"


def test_stale_invoice_holds():
    assert effects(validate(inv(invoice_date="2025-06-01"), TODAY))["invoice_date"] == "hold"


def test_low_confidence_holds():
    c = inv()["confidence"] | {"totals": 0.6}
    assert effects(validate(inv(confidence=c), TODAY))["confidence"] == "hold"


def test_low_confidence_on_absent_field_is_ignored():
    c = inv()["confidence"] | {"po_number": 0.0}
    assert effects(validate(inv(po_number=None, confidence=c), TODAY))["confidence"] == "none"


def test_foreign_currency_holds():
    assert effects(validate(inv(currency="USD"), TODAY))["currency"] == "hold"


# ---------------- PO balance / split PO ----------------
PO = {"po_number": "PO-2043", "vendor": "Kaveri Logistics LLP", "description": "Freight",
      "amount": 300000, "remaining_balance": 110000, "status": "open"}
VM = {"matched": True, "canonical_name": "Kaveri Logistics LLP", "vendor": VENDORS[1]}
PRIOR = [{"invoice_number": "KL/0871", "amount": 110000, "status": "approved"},
         {"invoice_number": "KL/0902", "amount": 80000, "status": "approved"}]


def po_checks(total, match_type="exact", po=PO):
    return effects(check_po(inv(total=total), {"match_type": match_type, "po": po, "method": "x"}, VM, PRIOR))


def test_within_balance_passes():
    assert po_checks(100000)["po_balance"] == "none"


def test_over_balance_within_tolerance_passes():
    assert po_checks(112000)["po_balance"] == "none"   # +1.8%


def test_split_po_overrun_holds():
    assert po_checks(123900)["po_balance"] == "hold"   # +12.6%


def test_split_po_detail_mentions_prior_billing():
    c = [c for c in check_po(inv(total=123900), {"match_type": "exact", "po": PO}, VM, PRIOR) if c["id"] == "po_balance"][0]
    assert "2 earlier invoice(s) billed ₹1,90,000" in c["detail"] and "12.6%" in c["detail"]


def test_inferred_po_holds_even_if_everything_fits():
    assert po_checks(1000, "inferred")["po_match"] == "hold"


def test_no_po_match_holds():
    e = effects(check_po(inv(), {"match_type": "none", "po": None, "reason": "none"}, VM, []))
    assert e["po_match"] == "hold"


def test_closed_po_holds():
    assert po_checks(1000, po=PO | {"status": "closed"})["po_open"] == "hold"


def test_po_of_another_vendor_holds():
    assert po_checks(1000, po=PO | {"vendor": "Bluepeak IT Solutions Pvt Ltd"})["po_vendor"] == "hold"


# ---------------- duplicates ----------------
LEDGER = [{"invoice_number": "INV-1042", "normalized_number": normalize_invoice_number("INV-1042"),
           "amount": 70800, "invoice_date": "2026-11-14", "status": "approved"},
          {"invoice_number": "INV-2000", "normalized_number": "INV2000", "amount": 500,
           "invoice_date": "2026-11-01", "status": "rejected"}]


def dup(**kw):
    return check_duplicate(inv(**kw), LEDGER)[0]


def test_normalize_invoice_number():
    assert normalize_invoice_number("inv - 1042") == normalize_invoice_number("INV1042") == "INV1042"


def test_exact_duplicate_rejects():
    assert dup(invoice_number="INV-1042")["effect"] == "reject"


def test_exact_duplicate_is_case_insensitive():
    assert dup(invoice_number="inv-1042")["effect"] == "reject"


def test_near_duplicate_holds():
    c = dup(invoice_number="INV1042", total=70800)
    assert c["effect"] == "hold" and c["data"]["kind"] == "normalized"


def test_same_amount_and_date_different_number_holds():
    c = dup(invoice_number="INV-9999", total=70800, invoice_date="2026-11-14")
    assert c["effect"] == "hold" and c["data"]["kind"] == "amount_date"


def test_resubmission_of_rejected_invoice_is_not_duplicate():
    assert dup(invoice_number="INV-2000")["effect"] == "none"


def test_new_invoice_passes():
    assert dup(invoice_number="INV-1043")["effect"] == "none"


HELD = {"invoice_number": "INV-3000", "normalized_number": "INV3000", "amount": 9000,
        "invoice_date": "2026-11-20", "status": "held"}


def test_resubmission_of_held_invoice_is_not_duplicate():
    c = check_duplicate(inv(invoice_number="inv-3000", total=9000, invoice_date="2026-11-20"), LEDGER + [HELD])[0]
    assert c["effect"] == "none" and c["data"]["resubmission"] and "Resubmission" in c["detail"]


def test_held_invoice_still_catches_other_numbers():
    # different number, same amount + date as the held invoice -> still a possible duplicate
    c = check_duplicate(inv(invoice_number="INV-3001", total=9000, invoice_date="2026-11-20"), LEDGER + [HELD])[0]
    assert c["effect"] == "hold" and c["data"]["kind"] == "amount_date"
    # number differing only by punctuation -> still a possible duplicate
    c = check_duplicate(inv(invoice_number="INV3000", total=9000), LEDGER + [HELD])[0]
    assert c["effect"] == "hold" and c["data"]["kind"] == "normalized"


def test_superseded_entries_are_ignored():
    gone = HELD | {"status": "superseded"}
    assert check_duplicate(inv(invoice_number="INV-3000", total=9000), [gone])[0]["effect"] == "none"


# ---------------- cross-check: AI extraction vs document text ----------------
from app.pipeline.validate import cross_check  # noqa: E402

OCR_TEXT = "GANGAPACKAGINGINDUSTRIES\nGSTIN:09AAGFG3456N1Z1\nInvoiceNo.:GPI-0388\nDate:27-11-2026\n" \
           "Sub Total\n70,000.00\nTOTAL(RS.)\n82,600.00"


def xc(**kw):
    base = dict(invoice_number="GPI-0388", vendor_tax_id="09AAGFG3456N1Z1", invoice_date="2026-11-27",
                po_number=None, currency="INR", total=82600)
    return cross_check(base | kw, OCR_TEXT, "ocr")


def test_cross_check_passes_despite_ocr_lost_spaces():
    c = xc()
    assert c["status"] == "pass" and c["effect"] == "none"


@pytest.mark.parametrize("field,value,needle", [
    ("total", 86200, "total"), ("invoice_number", "GPI-0383", "invoice number"),
    ("vendor_tax_id", "09AAGFG3456N1Z9", "GSTIN") , ("invoice_date", "2026-11-21", "invoice date"),
    ("po_number", "PO-2045", "PO number"), ("currency", "USD", "currency USD")])
def test_cross_check_holds_values_not_on_the_page(field, value, needle):
    c = xc(**{field: value})
    assert c["effect"] == "hold", c
    assert needle.lower() in c["detail"].lower() or field.replace("_", " ") in c["detail"]


@pytest.mark.parametrize("printed", ["26-Nov-2026", "26/11/2026", "November 26, 2026", "26.11.2026", "2026-11-26",
                                     "26 Nov 2026"])
def test_cross_check_compares_dates_in_every_sample_format(printed):
    ok = cross_check({"invoice_date": "2026-11-26"}, f"Invoice Date: {printed}", "text-layer")
    assert ok["status"] == "pass" and "invoice_date" in ok["detail"]          # actually compared, not skipped
    bad = cross_check({"invoice_date": "2026-11-25"}, f"Invoice Date: {printed}", "text-layer")
    assert bad["effect"] == "hold" and "invoice date" in bad["detail"]


def test_cross_check_flags_invented_currency():
    c = cross_check({"currency": "INR", "total": 100}, "Invoice Total\n100.00", "text-layer")
    assert c["effect"] == "hold" and "currency INR" in c["detail"]


def test_cross_check_holds_without_document_text():
    # a scan with no OCR text means nothing can vouch for the AI's reading -> human check
    c = cross_check({"total": 1}, "", None)
    assert c["effect"] == "hold" and "No independent document text" in c["detail"]


TOTALS = "Invoice No: AB-7781\nDescription\nWidget\n2\n125.00\n250.00\nSub Total\n250.00\nGST @ 18%\n45.00\nGrand Total\n295.00"


def test_cross_check_pins_line_amounts_and_subtotal():
    ok = {"invoice_number": "AB-7781", "line_items": [{"line_total": 250}], "subtotal": 250, "total": 295}
    assert cross_check(ok, TOTALS, "text-layer")["effect"] == "none"
    c = cross_check(ok | {"line_items": [{"line_total": 260}]}, TOTALS, "text-layer")
    assert c["effect"] == "hold" and "line 1 amount" in c["detail"]
    c = cross_check(ok | {"subtotal": 260}, TOTALS, "text-layer")
    assert c["effect"] == "hold" and "subtotal" in c["detail"]


def test_cross_check_total_must_be_next_to_a_total_label():
    # 250.00 is on the page, but as the Sub Total, not the Grand Total
    c = cross_check({"total": 250}, TOTALS, "text-layer")
    assert c["effect"] == "hold" and "not next to a 'Total' label" in c["detail"]


def test_cross_check_invoice_number_must_be_a_whole_token_next_to_its_label():
    text = "Invoice No: AB-7781\nBank A/c 5020007781\nGrand Total\n295.00"
    assert cross_check({"invoice_number": "ab 7781"}, text, "text-layer")["effect"] == "none"   # spacing/case ok
    assert cross_check({"invoice_number": "7781"}, text, "text-layer")["effect"] == "hold"      # inside A/c no.
    assert cross_check({"invoice_number": "B-778"}, text, "text-layer")["effect"] == "hold"     # partial token


def test_cross_check_short_invoice_number_needs_a_label():
    unlabelled = "Ref 12\nQty 12\nTotal\n50.00"
    c = cross_check({"invoice_number": "12"}, unlabelled, "text-layer")
    assert c["effect"] == "hold" and "too short" in c["detail"]
    assert cross_check({"invoice_number": "12"}, "Bill No. 12\nTotal\n50.00", "text-layer")["effect"] == "none"


# ---------------- validate: scans and confidence ----------------
from app.pipeline.validate import validate  # noqa: E402


def vcheck(cid, **kw):
    return next(c for c in validate(inv(**{k: v for k, v in kw.items() if k != "scanned"}),
                                    scanned=kw.get("scanned", False)) if c["id"] == cid)


def test_missing_critical_field_rejects_on_digital_but_holds_on_scan():
    assert vcheck("required_fields", invoice_number=None)["effect"] == "reject"
    c = vcheck("required_fields", invoice_number=None, scanned=True)
    assert c["effect"] == "hold" and "illegible" in c["detail"]


def test_confidence_outside_0_to_1_is_held():
    conf = {k: 0.99 for k in ("vendor_name", "invoice_number", "invoice_date", "po_number", "currency",
                               "line_items", "totals")}
    assert vcheck("confidence", confidence=conf)["effect"] == "none"
    c = vcheck("confidence", confidence=conf | {"totals": 95})
    assert c["effect"] == "hold" and "Invalid confidence" in c["detail"]


def test_offline_vendor_skips_document_title_lines():
    from app.pipeline.extract import regex_extract
    for title in ("TAX INVOICE", "Invoice", "ORIGINAL FOR RECIPIENT", "Bill of Supply"):
        d = regex_extract(f"{title}\nSharma Office Supplies Pvt Ltd\nInvoice No: X1\nTotal\n100.00")
        assert d["vendor_name"] == "Sharma Office Supplies Pvt Ltd", (title, d["vendor_name"])


# ---------------- edge cases: discounts, round-off, credit notes ----------------
def _by_id(checks):
    return {x["id"]: x for x in checks}


def test_discount_and_round_off_reconcile():
    # 32,379 - 5% discount 1,618.95 = 30,760.05; +18% GST 5,536.80 = 36,296.85; round off +0.15 = 36,297
    lines = [dict(description="Film", quantity=18, unit_price=1180.5, line_total=21249),
             dict(description="Tape", quantity=120, unit_price=92.75, line_total=11130)]
    ch = _by_id(validate(inv(line_items=lines, subtotal=32379, discount=1618.95, tax=5536.80,
                             round_off=0.15, total=36297), TODAY))
    assert ch["lines_vs_subtotal"]["status"] == "pass"
    assert ch["total_reconciles"]["status"] == "pass" and "discount" in ch["total_reconciles"]["detail"]


def test_discount_must_be_accounted_for():
    # Same invoice without the discount recorded: the total doesn't reconcile
    ch = _by_id(validate(inv(subtotal=1000, tax=171, total=1121), TODAY))
    assert ch["total_reconciles"]["effect"] == "reject"
    ch = _by_id(validate(inv(subtotal=1000, discount=50, tax=171, total=1121), TODAY))
    assert ch["total_reconciles"]["status"] == "pass"


def test_round_off_of_a_rupee_or_more_is_held():
    ch = _by_id(validate(inv(tax=180, round_off=25, total=1205), TODAY))
    assert ch["total_reconciles"]["effect"] == "hold" and "round-off" in ch["total_reconciles"]["detail"]


@pytest.mark.parametrize("kw", [dict(document_type="credit_note"),
                                dict(subtotal=-1000, tax=-180, total=-1180,
                                     line_items=[dict(description="Return", quantity=-2, unit_price=500,
                                                      line_total=-1000)])])
def test_credit_notes_are_never_payable(kw):
    ch = _by_id(validate(inv(**kw), TODAY))
    assert ch["document_type"]["effect"] == "hold"
    assert ch["total_reconciles"]["status"] == "pass"     # negative amounts still reconcile
    assert decide(list(ch.values())) == "HOLD"


@pytest.mark.parametrize("dtype,effect", [("invoice", "none"), ("proforma", "hold"), ("debit_note", "hold")])
def test_document_types(dtype, effect):
    assert _by_id(validate(inv(document_type=dtype), TODAY))["document_type"]["effect"] == effect


def test_credit_note_skips_po_balance_and_open_checks():
    po = {"po_number": "PO-2048", "vendor": "Kaveri Logistics LLP", "status": "closed",
          "amount": 320000, "remaining_balance": 0}
    out = check_po(inv(document_type="credit_note", total=40120), {"match_type": "exact", "po": po},
                   {"canonical_name": "Kaveri Logistics LLP"}, [])
    ids = {x["id"]: x for x in out}
    assert "po_open" not in ids and ids["po_balance"]["status"] == "skip"


def test_cross_check_catches_credit_note_passed_off_as_invoice():
    text = "CREDIT NOTE\nAcme\nCredit Note No: CN-77\nTotal Credit\n1,180.00\nSub Total 1,000.00\n1,000.00 INR"
    cc = cross_check(inv(invoice_number="CN-77", vendor_tax_id=None, po_number=None, invoice_date=None,
                         document_type="invoice"), text, "text-layer")
    assert cc["effect"] == "hold" and "document type" in cc["detail"]
    cc = cross_check(inv(invoice_number="CN-77", vendor_tax_id=None, po_number=None, invoice_date=None,
                         document_type="credit_note"), text, "text-layer")
    assert cc["status"] == "pass"


def test_offline_reader_handles_credit_notes_discounts_and_round_off():
    from app.pipeline.extract import regex_extract
    cn = regex_extract("Sharma Office Supplies Pvt Ltd\nCREDIT NOTE\nCredit Note No: SOS/CN/9\n"
                       "Against Invoice: SOS/118\nSub Total\n34,000.00\nCGST @ 9%\n3,060.00\n"
                       "SGST @ 9%\n3,060.00\nTotal Credit (INR)\n40,120.00")
    assert (cn["document_type"], cn["invoice_number"], cn["total"]) == ("credit_note", "SOS/CN/9", 40120)
    dr = regex_extract("Ganga\nInvoice No: G-1\nSub Total\n32,379.00\nLess: Discount (5%)\n-1,618.95\n"
                       "Taxable Value\n30,760.05\nCGST @ 9%\n2,768.40\nSGST @ 9%\n2,768.40\n"
                       "Round Off\n+0.15\nGrand Total (INR)\n36,297.00")
    assert (dr["subtotal"], dr["discount"], dr["round_off"], dr["total"]) == (32379, 1618.95, 0.15, 36297)
    neg = regex_extract("X\nInvoice No: 1\nTaxable Value\n100.00\nRound Off\n-0.40\nTotal\n117.60")
    assert (neg["subtotal"], neg["round_off"]) == (100, -0.40)


# ---------------- decision aggregation ----------------
def c(effect):
    return {"effect": effect, "status": "pass" if effect == "none" else "fail"}


def test_decide_precedence():
    assert decide([c("none"), c("none")]) == "APPROVE"
    assert decide([c("none"), c("hold")]) == "HOLD"
    assert decide([c("hold"), c("reject")]) == "REJECT"


@pytest.mark.parametrize("raw,expected", [("PO-2041", "PO-2041"), ("PO 2041", "PO-2041"), ("P.O. #2041", "PO-2041"),
                                          ("po2041", "PO-2041"), ("2041", "PO-2041")])
def test_normalize_po(raw, expected):
    assert normalize_po(raw) == expected
