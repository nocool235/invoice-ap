"""Stage 2 - VALIDATE: is the extracted invoice internally consistent and complete?"""
from __future__ import annotations

import re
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


def validate(inv: dict, today: date | None = None, scanned: bool = False) -> list[dict]:
    today = today or date.today()
    out: list[dict] = []

    # 1. Critical fields -> REJECT if missing (we cannot pay what we cannot identify).
    #    On a SCAN, a "missing" field may just be illegible to OCR/AI rather than absent from
    #    the invoice, so it's HELD for a human to read the PDF instead of sent back to the vendor.
    missing_crit = [f for f in config.CRITICAL_FIELDS if not _present(inv.get(f))]
    if missing_crit and scanned:
        out.append(check("required_fields", "Critical fields present", "fail",
                         "Could not read critical field(s) from the scan: "
                         + ", ".join(FIELD_LABELS[f] for f in missing_crit)
                         + ". They may be illegible rather than missing; read them from the PDF.",
                         "hold", missing=missing_crit, scanned=True))
    elif missing_crit:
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
    # A score outside 0-1 (e.g. 95 meaning 95%) is malformed model output: don't trust it,
    # and don't let it pass the threshold by being "large".
    invalid = {k: v for k, v in conf.items() if v is not None and not (0 <= v <= 1)}
    low = {k: v for k, v in conf.items()
           if _present(inv.get(present_map.get(k, k))) and v is not None and v < config.CONFIDENCE_THRESHOLD}
    if invalid:
        out.append(check("confidence", "Extraction confidence high", "warn",
                         "Invalid confidence score(s) " + ", ".join(f"{k}={v:g}" for k, v in invalid.items())
                         + " (must be 0-1); the extraction can't be trusted without a check.", "hold",
                         invalid=invalid, low=low))
    elif low:
        out.append(check("confidence", "Extraction confidence high", "warn",
                         "Low confidence on: " + ", ".join(f"{k} ({v:.2f})" for k, v in low.items())
                         + f" (threshold {config.CONFIDENCE_THRESHOLD}).", "hold", low=low))
    else:
        out.append(check("confidence", "Extraction confidence high", "pass",
                         f"All extracted fields ≥ {config.CONFIDENCE_THRESHOLD}."))
    return out


# --------------------------------------------------------------------------
# Cross-check: does what the AI extracted actually appear in the document?
# --------------------------------------------------------------------------
_NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_DATE_RE = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}"
                      r"|\d{1,2}[- ]?[A-Za-z]{3,9}[-, ]*\d{4}|[A-Za-z]{3,9} \d{1,2},? \d{4}")


def _alnum(s) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


_TOTAL_LABEL = re.compile(r"grand\s*total|invoice\s*total|total\s*amount|amount\s*(?:due|payable)|net\s*payable"
                          r"|balance\s*due|\btotal\b", re.I)
_NOT_TOTAL = re.compile(r"sub\s*-?\s*total|taxable|total\s*tax|tax\s*total|total\s*qty|total\s*quantity", re.I)
_INVNO_LABEL = re.compile(r"(?:invoice|inv\.?|bill)\s*(?:no\b|no\.|number|num\b|#)", re.I)
_SHORT_INVNO = 4   # fewer alphanumerics than this can't be verified without a label


def _amounts(text: str) -> set[float]:
    # Re-join numbers OCR split after a separator ('28, 000.00' -> '28,000.00'). Only after a
    # comma/dot and only across spaces: separate numbers on one line or on adjacent lines
    # ('1000 42.00 42,000.00') must stay separate.
    compact = re.sub(r"(?<=\d[,.])[ \t]+(?=\d)", "", text)
    out = set()
    for n in _NUM_RE.findall(compact):
        try:
            out.add(round(float(n.replace(",", "")), 2))
        except ValueError:
            pass
    return out


def _windows(lines: list[str], label_re, exclude_re=None, span: int = 2) -> list[str]:
    """Text of each line matching label_re plus the `span` lines after it (values are
    printed on the label's line or just below it in every layout we've seen)."""
    return ["\n".join(lines[i:i + 1 + span]) for i, ln in enumerate(lines)
            if label_re.search(ln) and not (exclude_re and exclude_re.search(ln))]


def _token_re(value: str):
    """Match an identifier as a whole token, tolerating spaces/punctuation between its
    characters (OCR drops or inserts them): 'GPI-0388' ~ 'GPI0388' ~ 'GPI - 0388'."""
    chars = [re.escape(c) for c in _alnum(value)]
    # Whole identifier only: '7781' must not match inside 'AB-7781' or 'KL/7781', so a
    # neighbouring joiner (-/._) attached to more alphanumerics also counts as "inside".
    before = r"(?<![A-Za-z0-9])(?<![A-Za-z0-9][-/._])"
    after = r"(?![A-Za-z0-9])(?![-/._][A-Za-z0-9])"
    return re.compile(before + r"[\s\-/._:]*".join(chars) + after, re.I)


def cross_check(inv: dict, doc_text: str, source: str | None) -> dict:
    """Verify AI-extracted fields against the document's own text (pypdf text layer, or
    local OCR for scans). A value the model returned that isn't on the page is a misread
    or an invention, so it's held for a human.

    Every amount that feeds the payment is pinned to the page: each line amount, the
    subtotal and the total. Together with the arithmetic checks this also pins the tax
    (total - subtotal), so the model can't 'fix' an arithmetic error to make it pass.
    The total must sit next to a total label, and the invoice number must appear as a
    whole token, so a coincidental match elsewhere on the page doesn't count."""
    label = "Extraction matches document text"
    if not source or not (doc_text or "").strip():
        return check("cross_check", label, "fail",
                     "No independent document text to verify the AI extraction against (no text layer, and "
                     "local OCR is unavailable or found nothing). Verify the fields against the PDF.",
                     "hold", source=None, mismatched=["no reference text"])
    lines = [ln.strip() for ln in doc_text.splitlines() if ln.strip()]
    text_an = _alnum(doc_text)
    amounts = _amounts(doc_text)
    dates = {d for d in (parse_date(m.group(0).strip(" ,")) for m in _DATE_RE.finditer(doc_text)) if d}
    where = "OCR text" if source == "ocr" else "PDF text layer"
    bad, checked, notes = [], [], []

    # Identifiers
    num = inv.get("invoice_number")
    if num:
        checked.append("invoice_number")
        tok = _token_re(num)
        labelled = _windows(lines, _INVNO_LABEL, span=1)
        too_short = not labelled and len(_alnum(num)) < _SHORT_INVNO
        if labelled:
            ok = any(tok.search(w) for w in labelled)       # must sit next to 'Invoice No.' etc.
        else:
            ok = not too_short and bool(tok.search(doc_text))
        if not ok:
            bad.append(f"invoice number '{num}'"
                       + (" (too short to verify without an 'Invoice No.' label)" if too_short else ""))
    if inv.get("vendor_tax_id"):
        checked.append("vendor_tax_id")
        if _alnum(inv["vendor_tax_id"]) not in text_an:
            bad.append(f"GSTIN '{inv['vendor_tax_id']}'")
    if inv.get("po_number"):
        checked.append("po_number")
        digits = re.sub(r"\D", "", inv["po_number"])
        if not digits or not re.search(rf"(?<!\d){digits}(?!\d)", doc_text):
            bad.append(f"PO number '{inv['po_number']}'")

    # Amounts
    if inv.get("total") is not None:
        checked.append("total")
        t = round(float(inv["total"]), 2)
        labelled = _windows(lines, _TOTAL_LABEL, _NOT_TOTAL)
        if labelled:
            if not any(t in _amounts(w) for w in labelled):
                bad.append(f"total {inr(t)} (not next to a 'Total' label)" if t in amounts else f"total {inr(t)}")
        elif t not in amounts:
            bad.append(f"total {inr(t)}")
        else:
            notes.append("no 'Total' label found; total matched elsewhere on the page")
    if inv.get("subtotal") is not None:
        checked.append("subtotal")
        if round(float(inv["subtotal"]), 2) not in amounts:
            bad.append(f"subtotal {inr(inv['subtotal'])}")
    line_bad = [f"line {i} amount {inr(li['line_total'])}" for i, li in enumerate(inv.get("line_items") or [], 1)
                if li.get("line_total") is not None and round(float(li["line_total"]), 2) not in amounts]
    if any(li.get("line_total") is not None for li in inv.get("line_items") or []):
        checked.append("line amounts")
    bad += line_bad

    if inv.get("currency"):
        checked.append("currency")
        cur = inv["currency"].upper()
        markers = {"INR": r"\bINR\b|\bRs\b|₹|\brupees?\b"}.get(cur, rf"\b{re.escape(cur)}\b")
        if not re.search(markers, doc_text, re.I):
            bad.append(f"currency {cur} (no {cur} marker printed)")
    d = parse_date(inv.get("invoice_date"))
    if d and dates:  # only judge dates when the text has any parseable date at all
        checked.append("invoice_date")
        if d not in dates:
            bad.append(f"invoice date {d.isoformat()}")

    note = (" Note: " + "; ".join(notes) + ".") if notes else ""
    if bad:
        return check("cross_check", label, "fail",
                     f"Not found in the {where}: " + "; ".join(bad) + ". The AI may have misread or "
                     "invented these; verify against the PDF." + note, "hold", source=source, mismatched=bad)
    return check("cross_check", label, "pass",
                 f"{len(checked)} field group(s) ({', '.join(checked)}) found in the {where}.{note}", source=source)
