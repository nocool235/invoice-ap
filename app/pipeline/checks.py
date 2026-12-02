"""A Check is one auditable rule result. `effect` is what the rule *does* to
the decision: none, hold or reject. decide.py only ever looks at effects."""
from __future__ import annotations


def check(cid: str, label: str, status: str, detail: str, effect: str = "none", **data) -> dict:
    assert status in ("pass", "fail", "warn", "skip", "info"), status
    assert effect in ("none", "hold", "reject"), effect
    return {"id": cid, "label": label, "status": status, "effect": effect, "detail": detail, "data": data}
