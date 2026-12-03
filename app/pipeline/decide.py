"""Stage 5 - DECIDE. A pure function of the rule effects:
    any 'reject' effect -> REJECT
    any 'hold' effect   -> HOLD FOR REVIEW
    otherwise           -> APPROVE
Claude may then *explain* the outcome in plain English, using only the rule
results; it cannot change it."""
from __future__ import annotations

import json

from .. import config
from . import llm
from .schemas import Explanation
from .util import inr

DECISION_WORD = {"APPROVE": "Approved", "HOLD": "Held for review", "REJECT": "Rejected"}

NEXT_STEPS = {
    "required_fields": "Ask the vendor to reissue the invoice with the missing details.",
    "optional_fields": "Key in or confirm the missing details before release.",
    "document_type": "Send to AP: apply the credit against the vendor's open invoices, or wait for the final tax invoice.",
    "line_math":"Return to vendor for a corrected invoice; do not pay the miscalculated amount.",
    "lines_vs_subtotal": "Return to vendor for a corrected invoice; do not pay the miscalculated amount.",
    "total_reconciles": "Return to vendor for a corrected invoice; do not pay the miscalculated amount.",
    "invoice_date": "Confirm the invoice date with the vendor.",
    "currency": "Confirm the exchange rate / PO currency with procurement.",
    "confidence": "Have a clerk verify the low-confidence fields against the PDF.",
    "cross_check": "Have a clerk compare the flagged fields with the PDF and correct them before release.",
    "extraction": "Run with AI extraction enabled, or key the invoice in manually.",
    "vendor_approved": "Route to procurement: onboard the vendor or confirm the invoice is not fraudulent.",
    "vendor_tax_id": "Verify the vendor's GSTIN and bank details by phone before paying.",
    "po_match": "Have the buyer confirm which PO this invoice should be booked against.",
    "po_vendor": "Check with procurement — the cited PO belongs to a different vendor.",
    "po_open": "Ask procurement whether the PO should be reopened or a new PO raised.",
    "po_balance": "Ask the PO owner to approve the overrun or raise a PO amendment.",
    "duplicate": "Compare with the earlier invoice; pay only if the vendor confirms it is a distinct bill.",
}

SYSTEM = """You write the one-paragraph explanation an accounts-payable clerk reads next to an automated invoice decision.
The decision has ALREADY been made by deterministic rules. You must not change, soften or question it.
Use ONLY facts present in the rule results provided; do not add numbers or reasons of your own.
Start with the decision word given (Approved / Held for review / Rejected), then the most important reason with exact figures (keep the ₹ amounts and Indian digit grouping exactly as written), then mention other flagged issues briefly.
2-3 sentences, plain text, no markdown, no bullet points."""


def decide(checks: list[dict]) -> str:
    effects = {c["effect"] for c in checks}
    if "reject" in effects:
        return "REJECT"
    if "hold" in effects:
        return "HOLD"
    return "APPROVE"


def reasons(checks: list[dict], decision: str) -> list[dict]:
    want = {"REJECT": ("reject", "hold"), "HOLD": ("hold",), "APPROVE": ()}[decision]
    order = {"reject": 0, "hold": 1}
    return sorted([c for c in checks if c["effect"] in want], key=lambda c: order[c["effect"]])


def next_steps(checks: list[dict], decision: str) -> list[str]:
    seen, out = set(), []
    for c in reasons(checks, decision):
        step = NEXT_STEPS.get(c["id"])
        if step and step not in seen:
            seen.add(step)
            out.append(step)
    if decision == "APPROVE":
        out.append("Release for payment in the next run per vendor terms.")
    return out


def template_explanation(decision: str, checks: list[dict], inv: dict | None, match: dict | None) -> str:
    inv = inv or {}
    who = f"invoice {inv.get('invoice_number') or '(no number)'} from {inv.get('vendor_name') or 'unknown vendor'}"
    if decision == "APPROVE":
        po = (match or {}).get("po") or {}
        n = sum(1 for c in checks if c["status"] == "pass")
        return (f"Approved: {who} for {inr(inv.get('total'))} matches {po.get('po_number')} exactly and fits within "
                f"its remaining balance of {inr(po.get('remaining_balance'))}. All {n} checks passed.")
    rs = reasons(checks, decision)
    main = rs[0]["detail"] if rs else ""
    rest = [c["detail"] for c in rs[1:]]
    text = f"{DECISION_WORD[decision]}: {who}. {main}"
    if rest:
        text += " Also: " + " ".join(rest)
    return text


def ai_explanation(decision: str, checks: list[dict], inv: dict | None) -> tuple[str, dict] | None:
    if not config.ai_enabled():
        return None
    facts = {
        "decision": DECISION_WORD[decision],
        "invoice": {k: (inv or {}).get(k) for k in ("vendor_name", "invoice_number", "total", "po_number")}
        | {"total_formatted": inr((inv or {}).get("total"))},
        "rule_results": [{"rule": c["label"], "status": c["status"], "effect": c["effect"], "detail": c["detail"]}
                         for c in checks if c["status"] != "skip"],
    }
    try:
        parsed, meta = llm.parse(Explanation, SYSTEM, json.dumps(facts, ensure_ascii=False, indent=2),
                                 effort="low", max_tokens=4000)
        return parsed.summary.strip(), meta
    except llm.LLMError:
        return None
