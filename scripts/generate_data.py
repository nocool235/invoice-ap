"""Generate the demo dataset: vendor master, purchase orders, prior invoice
history, and six invoice PDFs (each with its own vendor layout).

Invoice dates are relative to *today*, so re-run this script if the demo is
more than a few months after generation (the 365-day staleness rule).

    python scripts/generate_data.py
"""
from __future__ import annotations

import csv
import random
import sys
from datetime import date, timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
INV_DIR = DATA / "invoices"
TODAY = date.today()


def d(days_ago: int) -> date:
    return TODAY - timedelta(days=days_ago)


def inr(n: float) -> str:
    """Indian digit grouping: 141600 -> 1,41,600.00"""
    neg = n < 0
    whole, frac = f"{abs(n):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if neg else "") + whole + "." + frac


# --------------------------------------------------------------------------
# Master data
# --------------------------------------------------------------------------
VENDORS = [
    ("V001", "Sharma Office Supplies Pvt Ltd", "07AABCS1234F1Z5", "Delhi", "Net 30", "active"),
    ("V002", "Nimbus Cloud Services Pvt Ltd", "29AAECN5678K1Z2", "Karnataka", "Net 45", "active"),
    ("V003", "Kaveri Logistics LLP", "33AAKFK2345L1Z8", "Tamil Nadu", "Net 30", "active"),
    ("V004", "Bluepeak IT Solutions Pvt Ltd", "27AAFCB9012M1Z4", "Maharashtra", "Net 30", "active"),
    ("V005", "Ganga Packaging Industries", "09AAGFG3456N1Z1", "Uttar Pradesh", "Net 15", "active"),
    ("V006", "Deccan Facility Management Pvt Ltd", "36AAHCD7890P1Z6", "Telangana", "Net 30", "active"),
]

# po_number, vendor, description, amount, remaining_balance, status
POS = [
    ("PO-2041", "Sharma Office Supplies Pvt Ltd", "Office stationery & printer consumables (Q4)", 150000, 150000, "open"),
    ("PO-2042", "Nimbus Cloud Services Pvt Ltd", "Cloud hosting - annual commitment", 600000, 450000, "open"),
    ("PO-2043", "Kaveri Logistics LLP", "Inbound freight, Chennai DC (Oct-Dec)", 300000, 110000, "open"),
    ("PO-2044", "Bluepeak IT Solutions Pvt Ltd", "Laptop AMC & on-site support", 240000, 169200, "open"),
    ("PO-2045", "Ganga Packaging Industries", "Corrugated shipping boxes (3-ply / 5-ply)", 95000, 95000, "open"),
    ("PO-2046", "Ganga Packaging Industries", "Stretch film & BOPP packing tape", 40000, 40000, "open"),
    ("PO-2047", "Deccan Facility Management Pvt Ltd", "Housekeeping services - Hyderabad office", 250000, 250000, "open"),
    ("PO-2048", "Sharma Office Supplies Pvt Ltd", "Office furniture - 3rd floor fit-out", 320000, 0, "closed"),
]

# Invoices already processed before the demo starts (drives split-PO + duplicate checks)
# vendor, invoice_number, po_number, amount, days_ago, status
HISTORY = [
    ("Kaveri Logistics LLP", "KL/24-25/0871", "PO-2043", 110000, 52, "approved"),
    ("Kaveri Logistics LLP", "KL/24-25/0902", "PO-2043", 80000, 24, "approved"),
    ("Bluepeak IT Solutions Pvt Ltd", "INV-1042", "PO-2044", 70800, 18, "approved"),
    ("Nimbus Cloud Services Pvt Ltd", "NCS-2025-311", "PO-2042", 150000, 40, "approved"),
    ("Sharma Office Supplies Pvt Ltd", "SOS/2526/118", "PO-2048", 320000, 75, "approved"),
]


def write_csvs() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    with open(DATA / "approved_vendors.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["vendor_id", "vendor_name", "gstin", "state", "payment_terms", "status"])
        w.writerows(VENDORS)
    with open(DATA / "purchase_orders.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["po_number", "vendor", "description", "amount", "remaining_balance", "status"])
        w.writerows(POS)
    with open(DATA / "invoice_history.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["vendor", "invoice_number", "po_number", "amount", "invoice_date", "status"])
        for v, num, po, amt, ago, st in HISTORY:
            w.writerow([v, num, po, amt, d(ago).isoformat(), st])


# --------------------------------------------------------------------------
# PDF layouts (reportlab). Each vendor gets a visibly different template.
# --------------------------------------------------------------------------
W, H = A4


def _table(c, x, y, cols, widths, rows, header_fill=colors.HexColor("#1f2937"), font="Helvetica"):
    """Draw a simple table; numeric columns right-aligned. Returns y below table."""
    row_h = 7 * mm
    c.setFillColor(header_fill)
    c.rect(x, y - row_h, sum(widths), row_h, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont(font + "-Bold" if font == "Helvetica" else font, 9)
    cx = x
    for i, col in enumerate(cols):
        if i == 0 or i == 1 and len(cols) == 5:
            c.drawString(cx + 2 * mm, y - row_h + 2.3 * mm, col)
        else:
            c.drawRightString(cx + widths[i] - 2 * mm, y - row_h + 2.3 * mm, col)
        cx += widths[i]
    y -= row_h
    c.setFillColor(colors.black)
    c.setFont(font, 9)
    for r_i, row in enumerate(rows):
        if r_i % 2 == 1:
            c.setFillColor(colors.HexColor("#f3f4f6"))
            c.rect(x, y - row_h, sum(widths), row_h, stroke=0, fill=1)
            c.setFillColor(colors.black)
        cx = x
        for i, val in enumerate(row):
            if i == 0 or i == 1 and len(cols) == 5:
                c.drawString(cx + 2 * mm, y - row_h + 2.3 * mm, str(val))
            else:
                c.drawRightString(cx + widths[i] - 2 * mm, y - row_h + 2.3 * mm, str(val))
            cx += widths[i]
        y -= row_h
    c.setStrokeColor(colors.HexColor("#9ca3af"))
    c.line(x, y, x + sum(widths), y)
    return y


def _totals(c, x_label, x_val, y, pairs, bold_last=True):
    for i, (label, val) in enumerate(pairs):
        last = i == len(pairs) - 1
        c.setFont("Helvetica-Bold" if last and bold_last else "Helvetica", 10 if last else 9)
        c.drawRightString(x_label, y, label)
        c.drawRightString(x_val, y, val)
        y -= 6 * mm
    return y


def _summary_pairs(inv, sub_label, total_label, total_prefix=""):
    """Totals block: subtotal, optional discount + taxable value, taxes, optional round-off, total."""
    pairs = [(sub_label, inr(inv["subtotal"]))]
    if inv.get("discount"):
        pairs += [(f"Less: Discount ({inv['discount_pct']:g}%)", "-" + inr(inv["discount"])),
                  ("Taxable Value", inr(inv["subtotal"] - inv["discount"]))]
    pairs += [(k, inr(v)) for k, v in inv["taxes"]]
    if inv.get("round_off"):
        pairs.append(("Round Off", ("+" if inv["round_off"] > 0 else "") + inr(inv["round_off"])))
    return pairs + [(total_label, total_prefix + inr(inv["total"]))]


def layout_classic(path, inv):
    """Sharma-style: header bar, bill-to block, explicit PO, CGST/SGST split.
    Also used for the credit note (inv['title'] etc.) and the discount/round-off invoice."""
    title = inv.get("title", "TAX INVOICE")
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setTitle(f"{title.title()} {inv['number']}")
    c.setFillColor(colors.HexColor("#0f766e"))
    c.rect(0, H - 32 * mm, W, 32 * mm, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(18 * mm, H - 15 * mm, inv["vendor"])
    c.setFont("Helvetica", 9)
    c.drawString(18 * mm, H - 21 * mm, inv["vendor_addr"])
    c.drawString(18 * mm, H - 26 * mm, f"GSTIN: {inv['gstin']}")
    c.setFont("Helvetica-Bold", 20)
    c.drawRightString(W - 18 * mm, H - 17 * mm, title)

    c.setFillColor(colors.black)
    y = H - 45 * mm
    c.setFont("Helvetica-Bold", 9)
    c.drawString(18 * mm, y, "Bill To")
    c.setFont("Helvetica", 9)
    for i, line in enumerate(["Meridian Retail Pvt Ltd", "Accounts Payable, 4th Floor, Tower B",
                              "Cyber City, Gurugram 122002", "GSTIN: 06AAGCM4321Q1Z9"]):
        c.drawString(18 * mm, y - (i + 1) * 5 * mm, line)
    meta = [(inv.get("number_label", "Invoice No:"), inv["number"]),
            (inv.get("date_label", "Invoice Date:"), inv["date"].strftime("%d-%b-%Y"))]
    meta += inv.get("extra_meta", [])
    meta += [("PO Number:", inv.get("po") or "-"), ("Payment Terms:", inv.get("terms", "Net 30"))]
    for i, (k, v) in enumerate(meta):
        c.setFont("Helvetica-Bold", 9)
        c.drawString(120 * mm, y - i * 5 * mm, k)
        c.setFont("Helvetica", 9)
        c.drawString(150 * mm, y - i * 5 * mm, v)

    y = H - 85 * mm
    rows = [(li[0], li[1], inr(li[2]), inr(li[1] * li[2])) for li in inv["lines"]]
    y = _table(c, 18 * mm, y, ["Description", "Qty", "Rate (INR)", "Amount (INR)"],
               [90 * mm, 20 * mm, 32 * mm, 32 * mm], rows, colors.HexColor(inv.get("accent", "#0f766e")))
    y -= 8 * mm
    pairs = _summary_pairs(inv, "Sub Total", inv.get("total_label", "Grand Total (INR)"))
    y = _totals(c, 160 * mm, W - 20 * mm, y, pairs)
    c.setFont("Helvetica-Oblique", 8)
    for i, line in enumerate(inv.get("footer", ["Bank: HDFC Bank, A/c 50200012345678, IFSC HDFC0000123",
                                                "This is a computer generated invoice."])):
        c.drawString(18 * mm, 30 * mm - i * 5 * mm, line)
    c.save()


def layout_logistics(path, inv):
    """Kaveri-style: compact, left label column, IGST, 'Purchase Order Ref'."""
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setTitle(f"Invoice {inv['number']}")
    c.setFont("Helvetica-Bold", 16)
    c.drawString(18 * mm, H - 20 * mm, inv["vendor"].upper())
    c.setFont("Helvetica", 8.5)
    c.drawString(18 * mm, H - 25 * mm, inv["vendor_addr"] + "  |  GSTIN " + inv["gstin"])
    c.setStrokeColor(colors.HexColor("#b45309"))
    c.setLineWidth(2)
    c.line(18 * mm, H - 29 * mm, W - 18 * mm, H - 29 * mm)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(18 * mm, H - 38 * mm, "Freight Invoice")
    y = H - 47 * mm
    meta = [("Invoice #", inv["number"]), ("Date", inv["date"].strftime("%d/%m/%Y")),
            ("Purchase Order Ref", inv.get("po") or "N/A"), ("Customer", "Meridian Retail Pvt Ltd"),
            ("Place of Supply", "Haryana (06)")]
    for i, (k, v) in enumerate(meta):
        c.setFont("Helvetica", 9)
        c.drawString(18 * mm, y - i * 5.5 * mm, k)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(60 * mm, y - i * 5.5 * mm, v)
    y = H - 85 * mm
    rows = [(li[0], li[1], inr(li[2]), inr(li[1] * li[2])) for li in inv["lines"]]
    y = _table(c, 18 * mm, y, ["Service", "Trips", "Rate", "Amount"],
               [94 * mm, 18 * mm, 30 * mm, 32 * mm], rows, colors.HexColor("#b45309"))
    y -= 8 * mm
    pairs = [("Taxable Value", inr(inv["subtotal"]))] + [(k, inr(v)) for k, v in inv["taxes"]] + \
            [("Total Amount Due", "INR " + inr(inv["total"]))]
    _totals(c, 160 * mm, W - 20 * mm, y, pairs)
    c.setFont("Helvetica", 8)
    c.drawString(18 * mm, 25 * mm, "Payment by NEFT to ICICI Bank A/c 001105023456, IFSC ICIC0000011. E&OE.")
    c.save()


def layout_modern(path, inv):
    """Bluepeak / Orion style: minimalist, right-aligned meta, 'Bill No.'"""
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setTitle(f"Invoice {inv['number']}")
    accent = colors.HexColor(inv.get("accent", "#4f46e5"))
    c.setFillColor(accent)
    c.circle(24 * mm, H - 22 * mm, 6 * mm, stroke=0, fill=1)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(34 * mm, H - 21 * mm, inv["vendor"])
    c.setFont("Helvetica", 8.5)
    c.drawString(34 * mm, H - 26 * mm, inv["vendor_addr"])
    if inv.get("gstin"):
        c.drawString(34 * mm, H - 30.5 * mm, "GSTIN " + inv["gstin"])
    c.setFont("Helvetica", 26)
    c.setFillColor(colors.HexColor("#9ca3af"))
    c.drawRightString(W - 18 * mm, H - 24 * mm, "Invoice")
    c.setFillColor(colors.black)
    y = H - 45 * mm
    meta = [("Bill No.", inv["number"]), ("Issued", inv["date"].strftime("%B %d, %Y"))]
    if inv.get("po"):
        meta.append(("Your PO", inv["po"]))
    for i, (k, v) in enumerate(meta):
        c.setFont("Helvetica", 9)
        c.drawRightString(W - 55 * mm, y - i * 5.5 * mm, k)
        c.setFont("Helvetica-Bold", 9)
        c.drawRightString(W - 18 * mm, y - i * 5.5 * mm, v)
    c.setFont("Helvetica", 9)
    c.drawString(18 * mm, y, "Billed to: Meridian Retail Pvt Ltd, Gurugram")
    y = H - 72 * mm
    rows = [(li[0], li[1], inr(li[2]), inr(li[1] * li[2])) for li in inv["lines"]]
    y = _table(c, 18 * mm, y, ["Item", "Qty", "Unit Price", "Line Total"],
               [94 * mm, 18 * mm, 30 * mm, 32 * mm], rows, accent)
    y -= 8 * mm
    pairs = [("Subtotal", inr(inv["subtotal"]))] + [(k, inr(v)) for k, v in inv["taxes"]] + \
            [("Total", "INR " + inr(inv["total"]))]
    _totals(c, 160 * mm, W - 20 * mm, y, pairs)
    c.setFont("Helvetica", 8)
    c.drawString(18 * mm, 25 * mm, "Thank you for your business.")
    c.save()


def layout_services(path, inv):
    """Deccan-style: boxed grid, 'Ref. PO', separate tax summary."""
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setTitle(f"Invoice {inv['number']}")
    c.setStrokeColor(colors.black)
    c.rect(15 * mm, 15 * mm, W - 30 * mm, H - 30 * mm)
    c.setFont("Helvetica-Bold", 15)
    c.drawCentredString(W / 2, H - 27 * mm, inv["vendor"])
    c.setFont("Helvetica", 8.5)
    c.drawCentredString(W / 2, H - 32 * mm, inv["vendor_addr"])
    c.drawCentredString(W / 2, H - 36.5 * mm, "GSTIN: " + inv["gstin"])
    c.line(15 * mm, H - 41 * mm, W - 15 * mm, H - 41 * mm)
    c.setFont("Helvetica-Bold", 11)
    c.drawCentredString(W / 2, H - 47 * mm, "TAX INVOICE - SERVICES")
    y = H - 57 * mm
    c.setFont("Helvetica", 9)
    c.drawString(20 * mm, y, f"Invoice No: {inv['number']}")
    c.drawString(20 * mm, y - 5.5 * mm, f"Invoice Date: {inv['date'].strftime('%d.%m.%Y')}")
    c.drawString(115 * mm, y, f"Ref. PO: {inv.get('po') or '-'}")
    c.drawString(115 * mm, y - 5.5 * mm, "Service Period: Last month")
    y = H - 75 * mm
    rows = [(li[0], li[1], inr(li[2]), inr(li[1] * li[2])) for li in inv["lines"]]
    y = _table(c, 20 * mm, y, ["Particulars", "Qty", "Rate", "Amount"],
               [92 * mm, 18 * mm, 30 * mm, 30 * mm], rows, colors.HexColor("#374151"))
    y -= 8 * mm
    pairs = [("Sub Total", inr(inv["subtotal"]))] + [(k, inr(v)) for k, v in inv["taxes"]] + \
            [("Invoice Total", inr(inv["total"]))]
    _totals(c, 155 * mm, W - 22 * mm, y, pairs)
    c.setFont("Helvetica", 8)
    if inv.get("bank"):
        c.drawString(20 * mm, 28 * mm, inv["bank"])
    c.drawString(20 * mm, 22 * mm, "For Deccan Facility Management Pvt Ltd - Authorised Signatory")
    c.save()


def layout_multipage(path, inv):
    """Nimbus-style: long itemised cloud bill that runs onto a second page. Every page
    repeats the letterhead and table header; the totals are only on the last page."""
    c = canvas.Canvas(str(path), pagesize=A4)
    c.setTitle(f"Invoice {inv['number']}")
    accent = colors.HexColor("#0369a1")
    per_page = [22, 99]
    chunks, rest = [], list(inv["lines"])
    for n in per_page:
        if rest:
            chunks.append(rest[:n])
            rest = rest[n:]
    pages = len(chunks)
    for p, chunk in enumerate(chunks, 1):
        c.setFillColor(accent)
        c.rect(18 * mm, H - 24 * mm, 3 * mm, 12 * mm, stroke=0, fill=1)
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 14)
        c.drawString(24 * mm, H - 17 * mm, inv["vendor"])
        c.setFont("Helvetica", 8.5)
        c.drawString(24 * mm, H - 22 * mm, inv["vendor_addr"] + "  |  GSTIN " + inv["gstin"])
        c.setFont("Helvetica", 8.5)
        c.drawRightString(W - 18 * mm, H - 17 * mm, f"Page {p} of {pages}")
        y = H - 34 * mm
        if p == 1:
            c.setFont("Helvetica-Bold", 12)
            c.drawString(18 * mm, y, "TAX INVOICE")
            meta = [("Invoice Number:", inv["number"]), ("Invoice Date:", inv["date"].strftime("%d %B %Y")),
                    ("PO Reference:", inv["po"]), ("Billing Period:", "November 2026")]
            for i, (k, v) in enumerate(meta):
                c.setFont("Helvetica", 9)
                c.drawString(18 * mm, y - (i + 1) * 5.5 * mm, k)
                c.setFont("Helvetica-Bold", 9)
                c.drawString(50 * mm, y - (i + 1) * 5.5 * mm, v)
            c.setFont("Helvetica", 9)
            c.drawString(120 * mm, y - 5.5 * mm, "Billed to: Meridian Retail Pvt Ltd")
            c.drawString(120 * mm, y - 11 * mm, "Cyber City, Gurugram 122002")
            y -= 34 * mm
        else:
            c.setFont("Helvetica", 9)
            c.drawString(18 * mm, y, f"Invoice {inv['number']} (continued)")
            y -= 8 * mm
        rows = [(li[0], li[1], inr(li[2]), inr(li[1] * li[2])) for li in chunk]
        y = _table(c, 18 * mm, y, ["Description", "Qty", "Rate", "Amount"],
                   [96 * mm, 18 * mm, 28 * mm, 32 * mm], rows, accent)
        if p < pages:
            c.setFont("Helvetica-Oblique", 8)
            c.drawRightString(W - 18 * mm, y - 6 * mm, f"Continued on page {p + 1}")
        else:
            y -= 8 * mm
            _totals(c, 160 * mm, W - 20 * mm, y, _summary_pairs(inv, "Sub Total", "Amount Payable (INR)"))
        c.setFont("Helvetica", 7.5)
        c.drawString(18 * mm, 15 * mm, "Nimbus Cloud Services Pvt Ltd  |  billing@nimbus.example  |  E&OE")
        c.showPage()
    c.save()


def layout_scanned(path, inv):
    """Ganga-style: rendered to an image, rotated + noisy, saved as image-only PDF."""
    w, h = 1240, 1754  # A4 @ 150 dpi
    img = Image.new("L", (w, h), 250)
    dr = ImageDraw.Draw(img)

    def font(size, bold=False):
        for name in (["arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold else ["arial.ttf", "DejaVuSans.ttf"]):
            for base in ("C:/Windows/Fonts/", "/usr/share/fonts/truetype/dejavu/", ""):
                try:
                    return ImageFont.truetype(base + name, size)
                except OSError:
                    continue
        return ImageFont.load_default()

    f_big, f_b, f_n = font(40, True), font(22, True), font(21)
    dr.text((80, 80), inv["vendor"].upper(), font=f_big, fill=20)
    dr.text((80, 135), inv["vendor_addr"], font=f_n, fill=40)
    dr.text((80, 165), "GSTIN: " + inv["gstin"], font=f_n, fill=40)
    dr.line((80, 205, w - 80, 205), fill=30, width=3)
    dr.text((80, 230), "INVOICE", font=f_b, fill=20)
    dr.text((80, 275), f"Invoice No.: {inv['number']}", font=f_n, fill=25)
    dr.text((80, 305), f"Date: {inv['date'].strftime('%d-%m-%Y')}", font=f_n, fill=25)
    dr.text((700, 275), "To: Meridian Retail Pvt Ltd", font=f_n, fill=25)
    dr.text((700, 305), "Warehouse 3, Manesar, Haryana", font=f_n, fill=25)
    y = 380
    cols = [(80, "Description"), (690, "Qty"), (850, "Rate"), (1020, "Amount")]
    dr.rectangle((80, y - 8, w - 80, y + 34), outline=30, width=2)
    for x, t in cols:
        dr.text((x + 8, y), t, font=f_b, fill=20)
    y += 50
    for desc, qty, rate in inv["lines"]:
        dr.text((88, y), desc, font=f_n, fill=30)
        dr.text((698, y), str(qty), font=f_n, fill=30)
        dr.text((858, y), inr(rate), font=f_n, fill=30)
        dr.text((1028, y), inr(qty * rate), font=f_n, fill=30)
        y += 40
    dr.line((80, y, w - 80, y), fill=30, width=2)
    y += 25
    for label, val in [("Sub Total", inv["subtotal"])] + inv["taxes"] + [("TOTAL (Rs.)", inv["total"])]:
        dr.text((760, y), label, font=f_b if label.startswith("TOTAL") else f_n, fill=20)
        dr.text((1028, y), inr(val), font=f_b if label.startswith("TOTAL") else f_n, fill=20)
        y += 38
    dr.text((80, h - 220), "Goods once sold will not be taken back. Subject to Kanpur jurisdiction.", font=f_n, fill=60)
    dr.text((80, h - 180), "Authorised Signatory", font=f_n, fill=60)

    # Scanner artefacts: slight rotation, speckle noise, blur, uneven tone
    rnd = random.Random(7)
    img = img.rotate(1.6, resample=Image.BICUBIC, expand=False, fillcolor=235)
    px = img.load()
    for _ in range(9000):
        x, yy = rnd.randrange(w), rnd.randrange(h)
        px[x, yy] = rnd.choice((90, 140, 200))
    img = img.filter(ImageFilter.GaussianBlur(0.7))
    img.convert("RGB").save(str(path), "PDF", resolution=150.0)


# --------------------------------------------------------------------------
# Invoice definitions
# --------------------------------------------------------------------------
def build(lines, tax_spec, subtotal_override=None, discount_pct=0, round_to_rupee=False):
    subtotal = round(sum(q * r for _, q, r in lines), 2)
    stated_sub = subtotal_override if subtotal_override is not None else subtotal
    discount = round(stated_sub * discount_pct / 100, 2)
    taxable = round(stated_sub - discount, 2)
    taxes = [(label, round(taxable * rate, 2)) for label, rate in tax_spec]
    raw = round(taxable + sum(t for _, t in taxes), 2)
    total = float(round(raw)) if round_to_rupee else raw
    return dict(lines=lines, subtotal=stated_sub, taxes=taxes, total=total, discount=discount,
                discount_pct=discount_pct, round_off=round(total - raw, 2))


# 30 cloud line items for the multi-page invoice (deterministic)
_REGIONS = ["Mumbai", "Hyderabad", "Delhi"]
NIMBUS_LINES = [(f"{svc} - {_REGIONS[i % 3]} region", qty, rate) for i, (svc, qty, rate) in enumerate([
    ("Compute vCPU-hours (general purpose)", 2880, 4.5), ("Compute vCPU-hours (memory optimised)", 1440, 6.25),
    ("Block storage SSD (GB-month)", 4000, 6), ("Object storage standard (GB-month)", 12000, 1.6),
    ("Object storage archive (GB-month)", 30000, 0.25), ("Managed PostgreSQL (instance-hours)", 720, 28),
    ("Managed Redis cache (node-hours)", 720, 11.5), ("Load balancer (LB-hours)", 1440, 2.75),
    ("Data transfer out (GB)", 6500, 5.5), ("NAT gateway (hours)", 720, 3.8),
    ("Kubernetes control plane (cluster-hours)", 1440, 8), ("Container registry (GB-month)", 800, 2),
    ("Backup vault (GB-month)", 9000, 0.9), ("Snapshot storage (GB-month)", 2500, 1.2),
    ("DNS hosted zones", 12, 45), ("DNS queries (million)", 85, 32),
    ("CDN egress (GB)", 7200, 2.4), ("WAF rules (rule-month)", 40, 85),
    ("Log ingestion (GB)", 1800, 3.5), ("Log retention (GB-month)", 5400, 0.6),
    ("Monitoring custom metrics", 600, 2.5), ("Secrets manager (secret-month)", 150, 3),
    ("Message queue (million requests)", 220, 18), ("Serverless invocations (million)", 340, 16),
    ("Serverless compute (GB-seconds, thousands)", 5200, 1.4), ("VPN gateway (hours)", 720, 4.2),
    ("Dedicated IP addresses", 24, 280), ("Premium support (monthly)", 1, 18000),
    ("GPU hours (inference)", 96, 145), ("Data warehouse (TB scanned)", 38, 410),
])]


def invoices():
    return [
        ("happy_path.pdf", layout_classic, dict(
            vendor="Sharma Office Supplies Pvt Ltd", gstin="07AABCS1234F1Z5",
            vendor_addr="112, Naraina Industrial Area Phase II, New Delhi 110028",
            number="SOS/2526/164", date=d(6), po="PO-2041",
            **build([("A4 copier paper 75gsm (500 sheets)", 200, 320),
                     ("HP 88A toner cartridge", 20, 2100),
                     ("Heavy-duty stapler", 20, 450),
                     ("Whiteboard markers (box of 10)", 50, 100)],
                    [("CGST @ 9%", 0.09), ("SGST @ 9%", 0.09)]))),
        ("split_po_part3.pdf", layout_logistics, dict(
            vendor="Kaveri Logistics LLP", gstin="33AAKFK2345L1Z8",
            vendor_addr="No. 18, GST Road, Guindy, Chennai 600032",
            number="KL/24-25/0957", date=d(4), po="PO-2043",
            **build([("FTL 32ft Chennai to Bengaluru", 5, 13000),
                     ("FTL 32ft Chennai to Hyderabad", 2, 16500),
                     ("Loading / unloading charges", 7, 1000)],
                    [("IGST @ 18%", 0.18)]))),
        ("near_duplicate.pdf", layout_modern, dict(
            vendor="Bluepeak IT Solutions Pvt Ltd", gstin="27AAFCB9012M1Z4",
            vendor_addr="Unit 504, Lodha Supremus, Lower Parel, Mumbai 400013",
            number="INV1042", date=d(3), po="PO-2044",
            **build([("Laptop AMC - per device (monthly)", 40, 1200),
                     ("On-site support engineer (hours)", 24, 500)],
                    [("IGST @ 18%", 0.18)]))),
        ("scanned_no_po.pdf", layout_scanned, dict(
            vendor="Ganga Packaging Industries", gstin="09AAGFG3456N1Z1",
            vendor_addr="Plot 27, Panki Industrial Area, Kanpur 208022",
            number="GPI-0388", date=d(5), po=None,
            **build([("5-ply corrugated box 18x12x12 in", 1000, 42),
                     ("3-ply corrugated box 12x10x8 in", 1400, 20)],
                    [("CGST @ 9%", 0.09), ("SGST @ 9%", 0.09)]))),
        ("bad_math.pdf", layout_services, dict(
            vendor="Deccan Facility Management Pvt Ltd", gstin="36AAHCD7890P1Z6",
            vendor_addr="3rd Floor, Cyber Pearl, HITEC City, Hyderabad 500081",
            number="DFM/INV/2211", date=d(7), po="PO-2047",
            # Lines sum to 1,85,500 but the invoice states 1,95,500
            **build([("Housekeeping staff (per head, monthly)", 10, 14500),
                     ("Floor supervisor (monthly)", 1, 22000),
                     ("Cleaning consumables (lump sum)", 1, 18500)],
                    [("CGST @ 9%", 0.09), ("SGST @ 9%", 0.09)], subtotal_override=195500))),
        ("unknown_vendor.pdf", layout_modern, dict(
            vendor="Orion Trading Co.", gstin="24AAJFO6612R1Z3", accent="#be123c",
            vendor_addr="14, Ashram Road, Navrangpura, Ahmedabad 380009",
            number="ORN/7781", date=d(2), po="PO-2049",
            **build([("Ergonomic office chair", 6, 7500),
                     ("Monitor arm (dual)", 3, 1500)],
                    [("IGST @ 18%", 0.18)]))),
        # ---- edge cases ---------------------------------------------------
        # A credit note is money the vendor owes US: it must never be "approved for payment".
        ("credit_note.pdf", layout_classic, dict(
            vendor="Sharma Office Supplies Pvt Ltd", gstin="07AABCS1234F1Z5",
            vendor_addr="112, Naraina Industrial Area Phase II, New Delhi 110028",
            title="CREDIT NOTE", number_label="Credit Note No:", date_label="Date:",
            extra_meta=[("Against Invoice:", "SOS/2526/118")], terms="Adjust against dues",
            total_label="Total Credit (INR)", accent="#9f1239",
            footer=["Reason: 4 chairs returned (damaged in transit). Credit to be adjusted against future invoices.",
                    "This is a computer generated credit note."],
            number="SOS/CN/2526/009", date=d(3), po="PO-2048",
            **build([("Ergonomic office chair - returned (damaged)", 4, 8500)],
                    [("CGST @ 9%", 0.09), ("SGST @ 9%", 0.09)]))),
        # Same vendor name and layout, but the GSTIN (one character) and bank account changed:
        # the classic invoice-fraud pattern.
        ("gstin_mismatch.pdf", layout_services, dict(
            vendor="Deccan Facility Management Pvt Ltd", gstin="36AAHCD7890P1Z9",
            vendor_addr="3rd Floor, Cyber Pearl, HITEC City, Hyderabad 500081",
            bank="NEW BANK DETAILS: Yes Bank, A/c 0099887766554433, IFSC YESB0000999 - please update your records",
            number="DFM/INV/2236", date=d(4), po="PO-2047",
            **build([("Housekeeping staff (per head, monthly)", 10, 14500),
                     ("Floor supervisor (monthly)", 1, 22000),
                     ("Cleaning consumables (lump sum)", 1, 18500)],
                    [("CGST @ 9%", 0.09), ("SGST @ 9%", 0.09)]))),
        # 30 line items over two pages; totals only on page 2.
        ("multi_page.pdf", layout_multipage, dict(
            vendor="Nimbus Cloud Services Pvt Ltd", gstin="29AAECN5678K1Z2",
            vendor_addr="No. 9, Outer Ring Road, Bellandur, Bengaluru 560103",
            number="NCS-2025-347", date=d(3), po="PO-2042",
            **build(NIMBUS_LINES, [("IGST @ 18%", 0.18)]))),
        # Trade discount before tax, and the total rounded to the rupee.
        ("discount_roundoff.pdf", layout_classic, dict(
            vendor="Ganga Packaging Industries", gstin="09AAGFG3456N1Z1",
            vendor_addr="Plot 27, Panki Industrial Area, Kanpur 208022", accent="#1d4ed8",
            footer=["Bank: Punjab National Bank, A/c 0412002100034567, IFSC PUNB0041200",
                    "5% trade discount applied for payment within 15 days."],
            number="GPI-0402", date=d(2), po="PO-2046", terms="Net 15",
            **build([("Stretch film 23 micron, 500mm roll", 18, 1180.5),
                     ("BOPP packing tape 48mm x 65m", 120, 92.75)],
                    [("CGST @ 9%", 0.09), ("SGST @ 9%", 0.09)], discount_pct=5, round_to_rupee=True))),
        # Approved vendor, valid open PO - but the PO was issued to a different vendor.
        ("wrong_vendor_po.pdf", layout_modern, dict(
            vendor="Bluepeak IT Solutions Pvt Ltd", gstin="27AAFCB9012M1Z4",
            vendor_addr="Unit 504, Lodha Supremus, Lower Parel, Mumbai 400013",
            number="INV-1077", date=d(1), po="PO-2045",
            **build([("Laptop AMC - per device (monthly)", 40, 1200)],
                    [("IGST @ 18%", 0.18)]))),
    ]


def main() -> None:
    write_csvs()
    INV_DIR.mkdir(parents=True, exist_ok=True)
    for fname, layout, inv in invoices():
        layout(INV_DIR / fname, inv)
        print(f"  wrote {fname:22s} total INR {inr(inv['total']):>12s}  date {inv['date']}")
    print(f"Data written to {DATA}")


if __name__ == "__main__":
    sys.exit(main())
