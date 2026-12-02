from __future__ import annotations

import re
from datetime import date, datetime


def inr(n: float | None, symbol: str = "₹") -> str:
    """Indian digit grouping: 124000 -> ₹1,24,000 ; 1234.5 -> ₹1,234.50"""
    if n is None:
        return "—"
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
    s = whole if frac == "00" else f"{whole}.{frac}"
    return ("-" if neg else "") + symbol + s


def parse_amount(s: str | None) -> float | None:
    if s is None:
        return None
    s = re.sub(r"(?i)(inr|rs\.?|₹)", "", str(s)).replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


_DATE_FORMATS = ("%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y", "%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y",
                 "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y", "%d/%m/%y")


def parse_date(s: str | None) -> date | None:
    if not s:
        return None
    s = s.strip().rstrip(".")
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def pct(a: float, b: float) -> float:
    return round(100 * a / b, 1) if b else 0.0
