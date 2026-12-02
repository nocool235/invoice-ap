"""Stage 2 - VALIDATE: is the extracted invoice internally consistent and complete?"""
from __future__ import annotations

from datetime import date

from .. import config
from .checks import check
from .util import inr, parse_date

TOL = config.ROUNDING_TOLERANCE
FIELD_LABELS = {"vendor_name": "vendor name", "invoice_number": "invoice number", "total": "invoice total",
                "invoice_date": "invoice date", "currency": "currency", "subtotal": "subtotal",
                "line_items": "line items"}


def _present(v) -> bool:
    return v not in (None, "", [])


def validate(inv: dict, today: date | None = None) -> list[dict]:
    today = today or date.today()
    out: list[dict] = []

    # 1. Critical fields -> REJECT if missing (we cannot pay what we cannot identify)
    missing_crit = [f for f in config.CRITICAL_FIELDS if not _present(inv.get(f))]
    if missing_crit:
        out.append(check("required_fields", "Critical fields present", "fail",
                         "Missing critical field(s): " + ", ".join(FIELD_LABELS[f] for f in missing_crit)
                         + ". Cannot be paid without them.", "reject", missing=missing_crit))
    else:
        out.append(check("required_fields", "Critical fields present", "pass",
                         "Vendor, invoice number and total are all present."))

    # 2. Non-critical fields -> HOLD if missing
    missing_nc = [f for f in config.NON_CRITICAL_FIELDS if not _present(inv.get(f))]
    if missing_nc:
        out.append(check("optional_fields", "Supporting fields present", "warn",
                         "Missing: " + ", ".join(FIELD_LABELS[f] for f in missing_nc) + ".", "hold",
                         missing=missing_nc))
    else:
        out.append(check("optional_fields", "Supporting fields present", "pass",
                         "Date, currency, subtotal and line items are present."))

    # 3. Line arithmetic: qty x unit price = line total
    lines = inv.get("line_items") or []
    bad_lines = []
    checked = 0
    for i, li in enumerate(lines, 1):
        q, p, t = li.get("quantity"), li.get("unit_price"), li.get("line_total")
        if None in (q, p, t):
            continue
        checked += 1
        if abs(q * p - t) > TOL:
            bad_lines.append(f"line {i} '{li.get('description', '')[:40]}': {q:g} × {inr(p)} = "
                             f"{inr(q * p)}, invoice says {inr(t)}")
    if not checked:
        out.append(check("line_math", "Line items: qty × price = amount", "skip",
                         "No itemised quantity/price columns to verify."))
    elif bad_lines:
        out.append(check("line_math", "Line items: qty × price = amount", "fail",
                         "; ".join(bad_lines), "reject", errors=bad_lines))
    else:
        out.append(check("line_math", "Line items: qty × price = amount", "pass",
                         f"All {checked} line(s) multiply out correctly."))

    # 4. Sum of lines = subtotal
    subtotal, tax, total = inv.get("subtotal"), inv.get("tax"), inv.get("total")
    line_sum = round(sum((li.get("line_total") or 0) for li in lines), 2) if lines else None
    if line_sum is None or not all(li.get("line_total") is not None for li in lines):
        out.append(check("lines_vs_subtotal", "Line items add up to subtotal", "skip",
                         "Line totals not itemised; cannot reconcile to subtotal."))
    elif subtotal is None:
        out.append(check("lines_vs_subtotal", "Line items add up to subtotal", "skip",
                         f"No subtotal printed (lines sum to {inr(line_sum)})."))
    elif abs(line_sum - subtotal) > TOL:
        out.append(check("lines_vs_subtotal", "Line items add up to subtotal", "fail",
                         f"Line items sum to {inr(line_sum)} but stated subtotal is {inr(subtotal)} "
                         f"(difference {inr(subtotal - line_sum)}).", "reject",
                         line_sum=line_sum, subtotal=subtotal))
    else:
        out.append(check("lines_vs_subtotal", "Line items add up to subtotal", "pass",
                         f"Line items sum to {inr(line_sum)} = subtotal.", line_sum=line_sum))

    # 5. Subtotal + tax = total
    base = subtotal if subtotal is not None else line_sum
    if total is None or base is None:
        out.append(check("total_reconciles", "Subtotal + tax = total", "skip",
                         "Not enough figures printed to reconcile the total."))
    else:
        expected = round(base + (tax or 0), 2)
        if abs(expected - total) > TOL:
            out.append(check("total_reconciles", "Subtotal + tax = total", "fail",
                             f"{inr(base)} + tax {inr(tax or 0)} = {inr(expected)}, but invoice total is "
                             f"{inr(total)} (difference {inr(total - expected)}).", "reject",
                             expected=expected, total=total))
        else:
            out.append(check("total_reconciles", "Subtotal + tax = total", "pass",
                             f"{inr(base)} + tax {inr(tax or 0)} = {inr(total)}."))

    # 6. Invoice date sanity
    d = parse_date(inv.get("invoice_date"))
    if not d:
        out.append(check("invoice_date", "Invoice date is plausible", "skip"
                         if not inv.get("invoice_date") else "warn",
                         "No readable invoice date." if not inv.get("invoice_date")
                         else f"Unreadable date '{inv.get('invoice_date')}'.",
                         "none" if not inv.get("invoice_date") else "hold"))
    elif d > today:
        out.append(check("invoice_date", "Invoice date is plausible", "fail",
                         f"Invoice is dated {d.isoformat()}, which is in the future.", "hold"))
    elif (today - d).days > config.MAX_INVOICE_AGE_DAYS:
        out.append(check("invoice_date", "Invoice date is plausible", "fail",
                         f"Invoice is {(today - d).days} days old (limit {config.MAX_INVOICE_AGE_DAYS}).",
                         "hold"))
    else:
        out.append(check("invoice_date", "Invoice date is plausible", "pass",
                         f"Dated {d.isoformat()} ({(today - d).days} days ago)."))

    # 7. Currency matches the PO book
    cur = (inv.get("currency") or "").upper()
    if cur and cur != config.BASE_CURRENCY:
        out.append(check("currency", "Currency matches PO currency", "fail",
                         f"Invoice is in {cur}; POs are in {config.BASE_CURRENCY}.", "hold"))
    elif cur:
        out.append(check("currency", "Currency matches PO currency", "pass", f"{cur}."))

    # 8. Extraction confidence (only for fields that were actually found)
    conf = inv.get("confidence") or {}
    present_map = {"vendor_name": "vendor_name", "invoice_number": "invoice_number",
                   "invoice_date": "invoice_date", "po_number": "po_number", "currency": "currency",
                   "line_items": "line_items", "totals": "total"}
    low = {k: v for k, v in conf.items()
           if _present(inv.get(present_map.get(k, k))) and v is not None and v < config.CONFIDENCE_THRESHOLD}
    if low:
        out.append(check("confidence", "Extraction confidence high", "warn",
                         "Low confidence on: " + ", ".join(f"{k} ({v:.2f})" for k, v in low.items())
                         + f" (threshold {config.CONFIDENCE_THRESHOLD}).", "hold", low=low))
    else:
        out.append(check("confidence", "Extraction confidence high", "pass",
                         f"All extracted fields ≥ {config.CONFIDENCE_THRESHOLD}."))
    return out
