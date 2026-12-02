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
