"""Stage 4 - RULES: business controls against the procurement system.
Pure, deterministic functions; the DB is read through small injected lookups
so everything here is unit-testable."""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Callable

from .. import config
from ..db import normalize_invoice_number
from .checks import check
from .util import inr, pct

_SUFFIXES = {"pvt", "private", "ltd", "limited", "llp", "inc", "corp", "corporation", "co", "company",
             "the", "plc", "llc", "pte", "incorporated", "m/s", "ms"}


def normalize_vendor(name: str | None) -> str:
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    tokens = [t for t in s.split() if t not in _SUFFIXES]
    return " ".join(tokens)


def vendor_similarity(a: str | None, b: str | None) -> float:
    na, nb = normalize_vendor(a), normalize_vendor(b)
    if not na or not nb:
        return 0.0
    return round(SequenceMatcher(None, na, nb).ratio(), 3)


def match_vendor(name: str | None, vendors: list[dict]) -> dict:
    """Best vendor-master match. 'matched' only if similarity >= threshold and vendor is active."""
    best, score = None, 0.0
    for v in vendors:
        s = vendor_similarity(name, v["vendor_name"])
        if s > score:
            best, score = v, s
    matched = best is not None and score >= config.VENDOR_MATCH_THRESHOLD and best.get("status") == "active"
    return {"matched": matched, "vendor": best if matched else None, "closest": best, "score": score,
            "canonical_name": best["vendor_name"] if matched else (name or "")}


def is_credit(inv: dict) -> bool:
    dtype = (inv.get("document_type") or "").lower().replace(" ", "_").replace("-", "_")
    return dtype.startswith("credit") or (inv.get("total") is not None and inv["total"] < 0)


# --------------------------------------------------------------------------
def check_vendor(inv: dict, vm: dict) -> list[dict]:
    out = []
    name = inv.get("vendor_name")
    if vm["matched"]:
        v = vm["vendor"]
        how = "exact" if name and name.strip().lower() == v["vendor_name"].lower() else f"similarity {vm['score']:.2f}"
        out.append(check("vendor_approved", "Vendor is on the approved list", "pass",
                         f"'{name}' matched vendor master {v['vendor_id']} '{v['vendor_name']}' ({how}).",
                         vendor_id=v["vendor_id"], score=vm["score"]))
        gst = (inv.get("vendor_tax_id") or "").replace(" ", "").upper()
        if not gst:
            out.append(check("vendor_tax_id", "GSTIN matches vendor master", "skip", "No GSTIN printed."))
        elif gst == (v.get("gstin") or "").upper():
            out.append(check("vendor_tax_id", "GSTIN matches vendor master", "pass", f"GSTIN {gst} matches."))
        else:
            out.append(check("vendor_tax_id", "GSTIN matches vendor master", "fail",
                             f"Invoice GSTIN {gst} differs from vendor master {v.get('gstin')} — "
                             "possible impersonation or changed details; verify with the vendor.", "hold"))
    else:
        closest = vm.get("closest")
        hint = (f" Closest approved vendor: '{closest['vendor_name']}' (similarity {vm['score']:.2f}, "
                f"threshold {config.VENDOR_MATCH_THRESHOLD}).") if closest else ""
        out.append(check("vendor_approved", "Vendor is on the approved list", "fail",
                         f"'{name}' is not an approved vendor.{hint}", "reject", score=vm["score"]))
    return out


def check_po(inv: dict, match: dict, vm: dict, billed_on_po: list[dict]) -> list[dict]:
    out = []
    mt, po = match.get("match_type"), match.get("po")
    total = inv.get("total")
    if mt == "exact":
        out.append(check("po_match", "Matched to a purchase order", "pass",
                         f"Invoice cites {po['po_number']}, found in the PO book.", match_type="exact"))
    elif mt == "inferred":
        out.append(check("po_match", "Matched to a purchase order", "warn",
                         f"No usable PO number on the invoice; {po['po_number']} was inferred "
                         f"({match.get('method')}) — needs a human to confirm.", "hold", match_type="inferred"))
    else:
        reason = match.get("reason") or "No matching purchase order found."
        out.append(check("po_match", "Matched to a purchase order", "fail", reason, "hold", match_type="none"))
        return out

    # PO belongs to this vendor?
    sim = vendor_similarity(po["vendor"], vm.get("canonical_name") or inv.get("vendor_name"))
    if sim >= config.VENDOR_MATCH_THRESHOLD:
        out.append(check("po_vendor", "PO belongs to this vendor", "pass", f"{po['po_number']} is issued to {po['vendor']}."))
    else:
        out.append(check("po_vendor", "PO belongs to this vendor", "fail",
                         f"{po['po_number']} is issued to {po['vendor']}, not {inv.get('vendor_name')}.", "hold"))

    if is_credit(inv):
        # A credit reduces what we owe; it draws nothing from the PO, and crediting a closed
        # PO (e.g. a return after final billing) is normal.
        out.append(check("po_balance", "Within PO remaining balance", "skip",
                         f"Credit note against {po['po_number']} ({po['status']}); it does not draw on the PO."))
        return out
    if po["status"] != "open":
        out.append(check("po_open", "PO is open", "fail", f"{po['po_number']} is {po['status']}.", "hold"))
    else:
        out.append(check("po_open", "PO is open", "pass", f"{po['po_number']} is open."))

    # Balance, accounting for earlier invoices against the same PO (split billing)
    remaining = po["remaining_balance"]
    prior = [b for b in billed_on_po if b["status"] == "approved"]
    billed = round(sum(b["amount"] or 0 for b in prior), 2)
    history_note = (f"PO value {inr(po['amount'])}; {len(prior)} earlier invoice(s) billed {inr(billed)}; "
                    f"remaining {inr(remaining)}.")
    if total is None:
        out.append(check("po_balance", "Within PO remaining balance", "skip", "No invoice total. " + history_note))
        return out
    limit = round(remaining * (1 + config.PO_TOLERANCE_PCT / 100), 2)
    data = dict(po_amount=po["amount"], billed=billed, remaining=remaining, total=total,
                prior_invoices=[{"invoice_number": b["invoice_number"], "amount": b["amount"]} for b in prior])
    if total <= remaining:
        out.append(check("po_balance", "Within PO remaining balance", "pass",
                         f"{inr(total)} ≤ remaining {inr(remaining)} ({pct(total, remaining)}% of what's left). "
                         + history_note, **data))
    elif total <= limit:
        over = total - remaining
        out.append(check("po_balance", "Within PO remaining balance", "pass",
                         f"{inr(total)} exceeds remaining {inr(remaining)} by {inr(over)} "
                         f"({pct(over, remaining)}%), within the {config.PO_TOLERANCE_PCT:g}% tolerance. " + history_note,
                         **data))
    else:
        over = total - remaining
        out.append(check("po_balance", "Within PO remaining balance", "fail",
                         f"{inr(total)} exceeds {po['po_number']} remaining balance {inr(remaining)} by "
                         f"{inr(over)} ({pct(over, remaining)}%, tolerance {config.PO_TOLERANCE_PCT:g}%). "
                         + history_note, "hold", **data))
    return out


def check_duplicate(inv: dict, vendor_ledger: list[dict]) -> list[dict]:
    num = (inv.get("invoice_number") or "").strip()
    if not num:
        return [check("duplicate", "Not a duplicate", "skip", "No invoice number to compare.")]
    norm = normalize_invoice_number(num)
    # A HELD invoice was never paid. Submitting the same number again is a resubmission
    # (e.g. after the PO was amended): it replaces the held copy and is evaluated afresh.
    # db.commit_decision marks those copies 'superseded'. Held copies under any OTHER
    # number still count below, so they keep catching real duplicates.
    resubmits = [e for e in vendor_ledger
                 if e["status"] == "held" and e["invoice_number"].strip().upper() == num.upper()]
    live = [e for e in vendor_ledger if e["status"] not in ("rejected", "superseded") and e not in resubmits]
    note = (f" Resubmission: replaces earlier held submission of {num} "
            f"({inr(resubmits[-1]['amount'])}).") if resubmits else ""
    for e in live:
        if e["invoice_number"].strip().upper() == num.upper():
            return [check("duplicate", "Not a duplicate", "fail",
                          f"Exact duplicate: invoice {e['invoice_number']} from this vendor was already "
                          f"processed ({e['status']}, {inr(e['amount'])}, {e['invoice_date'] or 'no date'}).{note}",
                          "reject", match=e["invoice_number"], kind="exact")]
    for e in live:
        if e["normalized_number"] == norm:
            same_amt = e["amount"] is not None and inv.get("total") is not None and abs(e["amount"] - inv["total"]) <= 1
            return [check("duplicate", "Not a duplicate", "fail",
                          f"Possible duplicate: '{num}' looks like already-processed '{e['invoice_number']}' "
                          f"({e['status']}, {inr(e['amount'])}{', same amount' if same_amt else ''}).{note}",
                          "hold", match=e["invoice_number"], kind="normalized")]
    for e in live:
        if (e["amount"] is not None and inv.get("total") is not None and abs(e["amount"] - inv["total"]) <= 1
                and e["invoice_date"] and e["invoice_date"] == inv.get("invoice_date")):
            return [check("duplicate", "Not a duplicate", "fail",
                          f"Possible duplicate: same amount {inr(e['amount'])} and date as invoice "
                          f"{e['invoice_number']} under a different number.{note}", "hold",
                          match=e["invoice_number"], kind="amount_date")]
    return [check("duplicate", "Not a duplicate", "pass",
                  f"No earlier invoice from this vendor matches '{num}' (checked {len(live)}).{note}",
                  resubmission=bool(resubmits))]


def run_rules(inv: dict, match: dict, vm: dict,
              ledger_for_po: Callable[[str], list[dict]],
              ledger_for_vendor: Callable[[str], list[dict]]) -> list[dict]:
    out = check_vendor(inv, vm)
    billed = ledger_for_po(match["po"]["po_number"]) if match.get("po") else []
    out += check_po(inv, match, vm, billed)
    out += check_duplicate(inv, ledger_for_vendor(vm.get("canonical_name") or inv.get("vendor_name") or ""))
    return out
