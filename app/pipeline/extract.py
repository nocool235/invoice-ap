"""Stage 1 - EXTRACT.

Primary: the AI model reads the PDF (text or scanned image) and fills a strict schema.
Fallback (no API key / API failure): pypdf text layer + regex for digital PDFs,
local OCR (ocr.py) + regex for scans.
Either way the output has the same shape, so later stages don't care."""
from __future__ import annotations

import re

from pypdf import PdfReader

from .. import config
from . import llm, ocr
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
- document_type: from the printed title. "credit_note" for a Credit Note, "debit_note" for a Debit Note, "proforma" for a Proforma / Quotation, otherwise "invoice". For a credit note, invoice_number is the credit note's own number (not the invoice it refers to).
- discount: a discount printed between the subtotal and the taxable value, as a positive number. round_off: a printed "Round Off" line, keeping its sign. null if not printed.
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
    """Returns {'data': <InvoiceExtraction dict> | None, 'method', 'scanned', 'warnings', 'llm',
    'text_source', 'ocr', 'doc_text'}.

    doc_text is the document's own text (pypdf text layer, or local OCR for scans). It is
    the independent reference the AI extraction is cross-checked against, and the input
    to the offline regex extractor. The runner keeps it out of the stored stage output."""
    text = text_layer(path)
    has_text = len(text.strip()) >= 40
    warnings: list[str] = []
    ocr_info = None
    text_source = "text-layer" if has_text else None
    if not has_text:
        o = ocr.ocr_pdf(path)
        if o is not None:
            ocr_info = {k: v for k, v in o.items() if k != "text"}
            if len(o["text"].strip()) >= 40:
                text, text_source = o["text"], "ocr"
    base = {"scanned": not has_text, "text_source": text_source, "ocr": ocr_info, "doc_text": text if text_source else ""}

    if config.ai_enabled():
        try:
            parsed, meta = llm.parse(
                InvoiceExtraction, SYSTEM,
                [llm.pdf_block(path), {"type": "text", "text": "Extract this invoice."}],
                effort=config.EXTRACTION_EFFORT)
            data = parsed.model_dump()
            data["fields_not_found"] = sorted(set(data.get("fields_not_found") or []) | _missing(data))
            return {**base, "data": data, "method": "ai", "warnings": warnings, "llm": meta}
        except llm.LLMError as e:
            warnings.append(f"AI extraction failed ({e}); fell back to "
                            f"{'OCR' if text_source == 'ocr' else 'text-layer'} parsing.")

    if text_source == "text-layer":
        return {**base, "data": regex_extract(text), "method": "pypdf-regex", "warnings": warnings, "llm": None}
    if text_source == "ocr":
        data = regex_extract(text)
        # OCR + regex on a scan is the least reliable path: mark every found field below the
        # confidence threshold so the invoice is always held for a human to verify.
        data["confidence"] = {k: (min(v, config.OCR_FIELD_CONFIDENCE) if v else v)
                              for k, v in data["confidence"].items()}
        data["document_quality"] = "scanned"
        data["notes"] = (f"Extracted offline by local OCR (RapidOCR, mean box score {ocr_info['mean_score']}) "
                         "+ regex. Verify against the PDF.")
        return {**base, "data": data, "method": "ocr-regex", "warnings": warnings, "llm": None}

    # No text layer and no OCR text
    if ocr_info is None and not ocr.available():
        why = "local OCR is not installed/enabled"
    elif ocr_info is None:
        why = "the file could not be rendered (it may be corrupt)"
    else:
        why = "OCR found no readable text"
    return {**base, "data": None, "method": "none", "llm": None,
            "warnings": warnings + [f"Document has no text layer, {why}, and AI extraction is unavailable — "
                                    "check the file, or key the invoice in manually."]}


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


_DOC_TITLE = re.compile(r"(?:(?:tax|gst|proforma|pro-forma|commercial|retail|sales)\s+)?(?:invoice|bill)"
                        r"(?:\s+of\s+supply)?|(?:credit|debit)\s+note|cash\s+memo|(?:original|duplicate|triplicate)(?:\s+for\s+\w+)?"
                        r"|(?:invoice\s*)?\(?(?:original|duplicate|triplicate)[^)]*\)?|page\s+\d+(?:\s+of\s+\d+)?", re.I)


def regex_extract(text: str) -> dict:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    conf: dict[str, float] = {}

    # Vendor = first line that isn't a document title ("TAX INVOICE", "ORIGINAL FOR RECIPIENT"...).
    vendor = next((ln for ln in lines[:6] if not _DOC_TITLE.fullmatch(ln.strip(" :-|"))), None)
    if vendor and vendor.isupper():
        vendor = vendor.title().replace("Llp", "LLP")
    conf["vendor_name"] = 0.9 if vendor else 0.0

    gstin = re.search(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][A-Z\d]Z[A-Z\d]\b", text)

    # Document type from the title near the top of the first page
    head = "\n".join(lines[:12]).lower()
    doc_type = ("credit_note" if re.search(r"credit\s+note", head) else
                "debit_note" if re.search(r"debit\s+note", head) else
                "proforma" if re.search(r"pro-?\s?forma|quotation", head) else "invoice")

    inv_no = None
    # A credit/debit note's own number comes first: it also cites the invoice it adjusts.
    m = re.search(r"(?:Credit|Debit)\s*Note\s*(?:No\.?|Number|#)\s*[:\-]?\s*\n?\s*([A-Z0-9][A-Z0-9/\-_.]*)",
                  text, re.I) if doc_type in ("credit_note", "debit_note") else None
    m = m or re.search(r"(?:Invoice\s*(?:No\.?|Number|#)|Bill\s*No\.?)\s*[:\-]?\s*\n?\s*([A-Z0-9][A-Z0-9/\-_.]*)",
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

    currency = "INR" if re.search(r"\bINR\b|\bRs\b|₹|\brupees?\b", text, re.I) else None
    conf["currency"] = 0.9 if currency else 0.0

    # Totals block: label line followed by value (same line or next line)
    subtotal = tax = total = taxable = discount = round_off = None
    tax_sum = 0.0
    tax_found = False
    for i, ln in enumerate(lines):
        low = ln.lower().rstrip(":")
        val, negative = None, False
        m = re.search(r"(" + _NUM + r")\s*$", ln)
        label = low
        nxt = re.fullmatch(r"([+-]?)\s*(" + _NUM + r")", lines[i + 1].strip()) if i + 1 < len(lines) else None
        if m and not _is_num(ln) and not re.fullmatch(r"[+-]\s*" + _NUM, ln.strip()):
            val = parse_amount(m.group(1))
            label = low[: m.start()].strip()
            negative = ln[: m.start()].rstrip().endswith("-")
        elif nxt:   # value printed on the line below its label, possibly signed (-1,618.95 / +0.15)
            val = parse_amount(nxt.group(2))
            negative = nxt.group(1) == "-"
        if val is None:
            continue
        label = re.sub(r"\(.*?\)|inr|rs\.?|:", "", label).strip(" +-")
        if label in ("sub total", "subtotal"):
            subtotal = val
        elif label == "taxable value":
            taxable = val
        elif "discount" in label:
            discount = abs(val)
        elif re.fullmatch(r"round(?:ing)?\s*off|rounding", label):
            round_off = -val if negative else val
        elif re.match(r"^(c|s|i|u)?gst\b|^tax\b|^vat\b|^cess\b", label):
            tax_sum += val
            tax_found = True
        elif label in ("grand total", "total amount due", "invoice total", "total", "amount payable",
                       "total credit", "total debit", "net payable"):
            total = val
    tax = round(tax_sum, 2) if tax_found else None
    # 'Taxable Value' is the subtotal only when no separate 'Sub Total' is printed; after a
    # discount it is subtotal - discount.
    if subtotal is None and taxable is not None:
        subtotal = round(taxable + (discount or 0), 2)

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
        document_type=doc_type, vendor_name=vendor, vendor_tax_id=gstin.group(0) if gstin else None, invoice_number=inv_no,
        invoice_date=inv_date, po_number=po_number, currency=currency, line_items=items,
        subtotal=subtotal, discount=discount, round_off=round_off, tax=tax, total=total, confidence=conf, document_quality="digital",
        notes="Extracted offline from the PDF text layer with pypdf + regex (no AI).",
    )
    data["fields_not_found"] = sorted(_missing(data))
    return data
