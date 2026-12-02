"""Stage 1 - EXTRACT.

Primary: Claude reads the PDF (text or scanned image) and fills a strict schema.
Fallback (no API key / API failure): pypdf text layer + regex, text PDFs only.
Either way the output has the same shape, so later stages don't care."""
from __future__ import annotations

import re

from pypdf import PdfReader

from .. import config
from . import llm
from .schemas import InvoiceExtraction
from .util import parse_amount, parse_date

SYSTEM = """You are the data-extraction step of an accounts-payable system. Another system makes the payment decision using your output, so accuracy matters more than completeness.

Rules:
- Extract fields exactly as printed. NEVER guess, infer or compute a field that is not printed. If a field is absent or illegible, return null and add its name to fields_not_found.
- vendor_name is the seller issuing the invoice, not the bill-to customer. vendor_tax_id is the seller's GSTIN/VAT/tax ID.
- po_number: only a reference explicitly labelled as a purchase order (PO, P.O., Purchase Order, Your PO, Ref. PO). Do not treat other references as a PO.
- invoice_date: convert to ISO YYYY-MM-DD. Indian invoices use day-first dates (dd/mm/yyyy).
- Amounts: plain numbers, no currency symbols or separators. Indian grouping 1,24,000 = 124000.
- tax: the sum of all printed tax lines (CGST + SGST + IGST + cess...). If no tax line is printed, null.
- subtotal/total: as printed. Do NOT correct arithmetic errors and do NOT fill a missing total by adding things up — report what the document says.
- line_items: one entry per printed row; null for any printed column that is missing.
- currency: ISO code (INR if the document shows Rs., INR or ₹).
- confidence (0-1, per field group): 0.95+ clearly printed and legible; 0.7-0.9 legible but ambiguous label or format; below 0.7 partly illegible or uncertain; 0 if absent.
- document_quality: "digital" if it is machine-generated text, "scanned" if it is an image or scan."""

FIELD_KEYS = ("vendor_name", "invoice_number", "invoice_date", "po_number", "currency",
              "line_items", "subtotal", "tax", "total")


def text_layer(path) -> str:
    try:
        reader = PdfReader(str(path))
        return "\n".join((p.extract_text() or "") for p in reader.pages)
    except Exception:
        return ""


def extract(path) -> dict:
    """Returns {'data': <InvoiceExtraction dict> | None, 'method', 'scanned', 'warnings', 'llm'}."""
    text = text_layer(path)
    has_text = len(text.strip()) >= 40
    warnings: list[str] = []

    if config.ai_enabled():
        try:
            parsed, meta = llm.parse(
                InvoiceExtraction, SYSTEM,
                [llm.pdf_block(path), {"type": "text", "text": "Extract this invoice."}],
                effort=config.EXTRACTION_EFFORT)
            data = parsed.model_dump()
            data["fields_not_found"] = sorted(set(data.get("fields_not_found") or []) | _missing(data))
            return {"data": data, "method": "ai", "scanned": not has_text,
                    "warnings": warnings, "llm": meta}
        except llm.LLMError as e:
            warnings.append(f"AI extraction failed ({e}); fell back to text-layer parsing.")

    if not has_text:
        return {"data": None, "method": "none", "scanned": True, "llm": None,
                "warnings": warnings + ["Document has no text layer (scanned image) and AI extraction "
                                        "is unavailable — needs AI extraction or manual keying."]}
    data = regex_extract(text)
    return {"data": data, "method": "pypdf-regex", "scanned": False, "warnings": warnings, "llm": None}


def _missing(data: dict) -> set[str]:
    out = set()
    for k in FIELD_KEYS:
        v = data.get(k)
        if v is None or v == "" or v == []:
            out.add(k)
    return out


# --------------------------------------------------------------------------
# Offline fallback: regex over the pypdf text layer
# --------------------------------------------------------------------------
_NUM = r"(?:INR|Rs\.?|₹)?\s*[\d,]+(?:\.\d{1,2})?"
_HEADER_WORDS = {"description", "service", "item", "particulars", "qty", "quantity", "trips", "rate",
                 "amount", "unit price", "line total", "rate (inr)", "amount (inr)", "price", "hsn"}


def _after_label(text: str, label_re: str) -> str | None:
    m = re.search(label_re + r"\s*[:\-]?\s*\n?\s*([^\n]+)", text, re.I)
    return m.group(1).strip() if m else None


def _is_num(s: str) -> bool:
    return re.fullmatch(_NUM, s.strip()) is not None


def regex_extract(text: str) -> dict:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    conf: dict[str, float] = {}

    vendor = lines[0] if lines else None
    if vendor and vendor.isupper():
        vendor = vendor.title().replace("Llp", "LLP").replace("Pvt", "Pvt")
    conf["vendor_name"] = 0.9 if vendor else 0.0

    gstin = re.search(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d]\b", text)

    inv_no = None
    m = re.search(r"(?:Invoice\s*(?:No\.?|Number|#)|Bill\s*No\.?)\s*[:\-]?\s*\n?\s*([A-Z0-9][A-Z0-9/\-_.]*)",
                  text, re.I)
    if m:
        inv_no = m.group(1).strip()
    conf["invoice_number"] = 0.9 if inv_no else 0.0

    inv_date = None
    for label in (r"Invoice\s*Date", r"\bIssued", r"\bDate"):
        raw = _after_label(text, label)
        if raw:
            d = parse_date(raw.split("  ")[0])
            if d:
                inv_date = d.isoformat()
                break
    conf["invoice_date"] = 0.9 if inv_date else 0.0

    po = re.search(r"\bP\.?O\.?[-\s]?(\d{3,6})\b", text)
    po_number = f"PO-{po.group(1)}" if po else None
    conf["po_number"] = 0.9 if po_number else 0.0

    currency = "INR" if re.search(r"\bINR\b|Rs\.?|₹", text) else None
    conf["currency"] = 0.9 if currency else 0.0

    # Totals block: label line followed by value (same line or next line)
    subtotal = tax = total = None
    tax_sum = 0.0
    tax_found = False
    for i, ln in enumerate(lines):
        low = ln.lower().rstrip(":")
        val = None
        m = re.search(r"(" + _NUM + r")\s*$", ln)
        label = low
        if m and not _is_num(ln):
            val = parse_amount(m.group(1))
            label = low[: m.start()].strip()
        elif i + 1 < len(lines) and _is_num(lines[i + 1]):
            val = parse_amount(lines[i + 1])
        if val is None:
            continue
        label = re.sub(r"\(.*?\)|inr|rs\.?|:", "", label).strip()
        if label in ("sub total", "subtotal", "taxable value"):
            subtotal = val
        elif re.match(r"^(c|s|i|u)?gst\b|^tax\b|^vat\b|^cess\b", label):
            tax_sum += val
            tax_found = True
        elif label in ("grand total", "total amount due", "invoice total", "total", "amount payable"):
            total = val
    tax = round(tax_sum, 2) if tax_found else None

    # Line items: between the table header and the subtotal label
    items = []
    start = next((i for i, ln in enumerate(lines) if ln.lower() in ("description", "service", "item", "particulars")), None)
    if start is not None:
        j = start + 1
        while j < len(lines) and lines[j].lower() in _HEADER_WORDS:
            j += 1
        while j < len(lines):
            low = lines[j].lower()
            if low.startswith(("sub total", "subtotal", "taxable value")):
                break
            same = re.match(r"^(.*?\D)\s+(" + _NUM + r")\s+(" + _NUM + r")\s+(" + _NUM + r")$", lines[j])
            if same:
                items.append(dict(description=same.group(1).strip(), quantity=parse_amount(same.group(2)),
                                  unit_price=parse_amount(same.group(3)), line_total=parse_amount(same.group(4))))
                j += 1
            elif j + 3 < len(lines) and all(_is_num(lines[j + k]) for k in (1, 2, 3)):
                items.append(dict(description=lines[j], quantity=parse_amount(lines[j + 1]),
                                  unit_price=parse_amount(lines[j + 2]), line_total=parse_amount(lines[j + 3])))
                j += 4
            else:
                j += 1
    conf["line_items"] = 0.9 if items else 0.0
    conf["totals"] = 0.9 if total is not None else 0.0

    data = dict(
        vendor_name=vendor, vendor_tax_id=gstin.group(0) if gstin else None, invoice_number=inv_no,
        invoice_date=inv_date, po_number=po_number, currency=currency, line_items=items,
        subtotal=subtotal, tax=tax, total=total, confidence=conf, document_quality="digital",
        notes="Extracted offline from the PDF text layer with pypdf + regex (no AI).",
    )
    data["fields_not_found"] = sorted(_missing(data))
    return data
