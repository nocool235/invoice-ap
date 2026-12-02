"""Run the 6 sample invoices through the real pipeline (no server needed) and
print a results table. Resets the demo data first.

    python scripts/run_samples.py            # uses AI if GEMINI_API_KEY or ANTHROPIC_API_KEY is set
    python scripts/run_samples.py --offline  # force the offline extractor
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if "--offline" in sys.argv:
    os.environ["DISABLE_AI"] = "1"
os.environ.setdefault("DEMO_STAGE_DELAY_MS", "0")

from app import config, db  # noqa: E402
from app.pipeline.runner import start_run  # noqa: E402
from app.pipeline.util import inr  # noqa: E402

EXPECTED = [
    ("happy_path.pdf", "APPROVE"),
    ("split_po_part3.pdf", "HOLD"),
    ("near_duplicate.pdf", "HOLD"),
    ("scanned_no_po.pdf", "HOLD"),
    ("bad_math.pdf", "REJECT"),
    ("unknown_vendor.pdf", "REJECT"),
]


def main() -> int:
    db.init()
    db.reset()
    print(f"Mode: {'AI (' + config.MODEL + ')' if config.ai_enabled() else 'offline (pypdf + regex)'}\n")
    rows, ok_all = [], True
    for fname, expected in EXPECTED:
        run_id = start_run(str(config.INVOICE_DIR / fname), fname, background=False)
        run = db.get_run(run_id)
        res = run["result"] or {}
        main_reason = (res.get("reasons") or [{}])[0].get("detail", "all checks passed")
        ok = run["decision"] == expected
        ok_all &= ok
        rows.append((fname, expected, run["decision"], "✔" if ok else "✘", run["po_number"] or "-",
                     run["match_type"] or "-", inr(run["total"]), f"{run['duration_ms']} ms", main_reason))
    w = [22, 9, 9, 2, 8, 9, 12, 8]
    hdr = ("File", "Expected", "Got", "", "PO", "Match", "Total", "Time")
    print("  ".join(h.ljust(n) for h, n in zip(hdr, w)) + "  Main reason")
    print("-" * 150)
    for r in rows:
        print("  ".join(str(c).ljust(n) for c, n in zip(r, w)) + "  " + r[-1][:95])
    print(f"\n{'ALL MATCH EXPECTED' if ok_all else 'MISMATCHES FOUND'}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
