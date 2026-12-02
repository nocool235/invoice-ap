"""Stage 3 - MATCH PO.

1. Exact: the invoice cites a PO number that exists.
2. Inferred: no (valid) PO number -> Claude suggests one from the vendor's open
   POs (keyword heuristic when offline) -> rules verify the suggestion.
An inferred match can never auto-approve; rules.py turns it into a HOLD."""
from __future__ import annotations

import json
import re

from .. import config
from . import llm
from .rules import vendor_similarity
from .schemas import PoSuggestion
from .util import inr

SYSTEM = """You help an accounts-payable team work out which purchase order an invoice belongs to when the invoice does not cite one.
You only SUGGEST; deterministic rules will verify your choice and a human confirms it.
- Choose only from the candidate list given. Never invent a PO number.
- Compare what was bought (line item descriptions vs PO description) first, then whether the invoice total fits the PO's remaining balance.
- If no candidate plausibly fits, return po_number = null.
- confidence 0-1. reasoning: one or two short sentences citing the evidence."""


def normalize_po(raw: str | None) -> str | None:
    if not raw:
        return None
    m = re.search(r"P\.?\s*O\.?\s*[-#:]?\s*(\d{3,6})", raw, re.I) or re.fullmatch(r"\s*(\d{3,6})\s*", raw)
    return f"PO-{m.group(1)}" if m else raw.strip().upper()


def _tokens(s: str) -> set[str]:
    return {t.rstrip("s") for t in re.findall(r"[a-z]{3,}", (s or "").lower())} - {"and", "the", "for", "per"}


def heuristic_suggest(inv: dict, candidates: list[dict]) -> PoSuggestion:
    text = " ".join(li.get("description", "") for li in inv.get("line_items") or [])
    words = _tokens(text)
    total = inv.get("total") or 0
    scored = []
    for po in candidates:
        overlap = len(words & _tokens(po["description"]))
        fits = total <= po["remaining_balance"] * (1 + config.PO_TOLERANCE_PCT / 100)
        scored.append((overlap + (1 if fits else 0), overlap, po))
    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored or scored[0][1] == 0 or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return PoSuggestion(po_number=None, confidence=0.0,
                            reasoning="No candidate PO clearly matches the invoice descriptions.")
    best = scored[0][2]
    return PoSuggestion(po_number=best["po_number"], confidence=0.65,
                        reasoning=f"Keyword overlap between line items and '{best['description']}'.")


def match_po(inv: dict, vm: dict, all_pos: list[dict]) -> dict:
    by_no = {p["po_number"]: p for p in all_pos}
    vendor_name = vm.get("canonical_name") or inv.get("vendor_name")
    result = {"match_type": "none", "po": None, "method": None, "cited_po": inv.get("po_number"),
              "candidates": [], "suggestion": None, "verification": [], "reason": None, "llm": None}

    cited = normalize_po(inv.get("po_number"))
    if cited and cited in by_no:
        result.update(match_type="exact", po=by_no[cited], method="PO number on invoice")
        return result
    if cited:
        result["reason"] = f"Invoice cites {cited}, which does not exist in the PO book."

    candidates = [p for p in all_pos if p["status"] == "open"
                  and vendor_similarity(p["vendor"], vendor_name) >= config.VENDOR_MATCH_THRESHOLD]
    result["candidates"] = [{k: p[k] for k in ("po_number", "description", "amount", "remaining_balance")}
                            for p in candidates]
    if not candidates:
        result["reason"] = (result["reason"] or "Invoice has no PO number.") + \
            f" No open POs exist for '{inv.get('vendor_name')}', so nothing to infer from."
        return result

    # Ask for a suggestion
    if config.ai_enabled():
        payload = {
            "invoice": {k: inv.get(k) for k in ("vendor_name", "invoice_number", "invoice_date", "total", "currency")}
            | {"line_items": [li.get("description") for li in inv.get("line_items") or []]},
            "candidate_pos": result["candidates"],
        }
        try:
            sug, meta = llm.parse(PoSuggestion, SYSTEM, json.dumps(payload, indent=2), effort="low")
            result["llm"], method = meta, "AI-suggested"
        except llm.LLMError as e:
            sug, method = heuristic_suggest(inv, candidates), f"keyword heuristic (AI failed: {e})"
    else:
        sug, method = heuristic_suggest(inv, candidates), "keyword heuristic (offline)"
    result["suggestion"] = sug.model_dump() | {"source": method}

    if not sug.po_number:
        result["reason"] = (result["reason"] or "Invoice has no PO number.") + \
            f" {len(candidates)} open PO(s) for this vendor, none clearly matches: {sug.reasoning}"
        return result

    # Rules verify the suggestion — the model never gets the final word
    po = by_no.get(normalize_po(sug.po_number))
    total = inv.get("total") or 0
    ver = [
        {"rule": "Suggested PO exists in candidate list", "ok": po is not None and po in candidates},
    ]
    if po:
        limit = po["remaining_balance"] * (1 + config.PO_TOLERANCE_PCT / 100)
        ver += [
            {"rule": f"PO vendor matches ({po['vendor']})",
             "ok": vendor_similarity(po["vendor"], vendor_name) >= config.VENDOR_MATCH_THRESHOLD},
            {"rule": f"Invoice {inr(total)} fits remaining {inr(po['remaining_balance'])} (+{config.PO_TOLERANCE_PCT:g}%)",
             "ok": total <= limit},
            {"rule": f"Suggestion confidence {sug.confidence:.2f} ≥ {config.PO_SUGGESTION_MIN_CONFIDENCE}",
             "ok": sug.confidence >= config.PO_SUGGESTION_MIN_CONFIDENCE},
        ]
    result["verification"] = ver
    if all(v["ok"] for v in ver):
        result.update(match_type="inferred", po=po, method=method)
    else:
        failed = "; ".join(v["rule"] for v in ver if not v["ok"])
        result["reason"] = (result["reason"] or "Invoice has no PO number.") + \
            f" Suggested {sug.po_number} was rejected by verification ({failed})."
    return result
