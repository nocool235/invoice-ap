"""OCR for scanned PDFs (no text layer), fully local: pypdfium2 renders each page,
RapidOCR (ONNX models bundled with the pip package) reads it.

Used two ways by extract.py:
  * offline: OCR text -> the same regex extractor used for digital PDFs;
  * with AI: OCR text is the independent "what's actually on the page" that the
    AI's extraction is cross-checked against (validate.cross_check).

Output layout mimics pypdf's text layer: one OCR box per line, in reading order
(row by row, left to right), so the regex extractor works unchanged."""
from __future__ import annotations

import statistics
import threading

from .. import config

_engine = None
_lock = threading.Lock()


def available() -> bool:
    if not config.OCR_ENABLED:
        return False
    try:
        import pypdfium2  # noqa: F401
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


def _get_engine():
    global _engine
    with _lock:
        if _engine is None:
            from rapidocr_onnxruntime import RapidOCR
            if config.OCR_LOW_MEMORY:
                # ~350 MB peak instead of ~600 MB: smaller page image, one thread, and no
                # upside-down-text model (scans arrive the right way up; deskew handles tilt).
                _engine = RapidOCR(max_side_len=config.OCR_MAX_SIDE, use_cls=False,
                                   intra_op_num_threads=config.OCR_THREADS, inter_op_num_threads=1)
            else:
                _engine = RapidOCR()
        return _engine


def ocr_pdf(path) -> dict | None:
    """Returns {'text', 'pages', 'boxes', 'mean_score'} or None if OCR is unavailable/failed."""
    if not available():
        return None
    try:
        import numpy as np
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(str(path))
        engine = _get_engine()
        lines, scores, pages = [], [], min(len(pdf), config.OCR_MAX_PAGES)
        for i in range(pages):
            img = np.array(pdf[i].render(scale=config.OCR_DPI / 72).to_pil().convert("RGB"))
            with _lock:  # the ONNX session is shared; keep calls serial
                result, _ = engine(img)
            boxes = [(pts, text, float(score)) for pts, text, score in (result or []) if text.strip()]
            lines += _reading_order(boxes)
            scores += [s for _, _, s in boxes]
        pdf.close()
    except Exception:  # corrupt PDF, render failure... -> caller treats as "no OCR text"
        return None
    return {"text": "\n".join(lines), "pages": pages, "boxes": len(scores),
            "mean_score": round(sum(scores) / len(scores), 3) if scores else 0.0}


def _reading_order(boxes: list) -> list[str]:
    """Sort OCR boxes row by row, left to right, correcting for a tilted scan."""
    if not boxes:
        return []
    items = []
    for pts, text, _ in boxes:
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        items.append({"x0": min(xs), "xc": sum(xs) / 4, "yc": sum(ys) / 4, "h": max(ys) - min(ys),
                      "w": max(xs) - min(xs), "slope": (pts[1][1] - pts[0][1]) / ((pts[1][0] - pts[0][0]) or 1),
                      "text": text.strip()})
    h = statistics.median(b["h"] for b in items) or 1
    # Skew from the top edges of wide boxes (reliable direction); 0 if none.
    wide = [b["slope"] for b in items if b["w"] > 3 * b["h"]]
    skew = statistics.median(wide) if wide else 0.0
    for b in items:
        b["y"] = b["yc"] - skew * b["xc"]  # y as if the page were straight
    items.sort(key=lambda b: b["y"])
    rows, cur = [], [items[0]]
    for b in items[1:]:
        if b["y"] - statistics.mean(x["y"] for x in cur) <= 0.6 * h:
            cur.append(b)
        else:
            rows.append(cur)
            cur = [b]
    rows.append(cur)
    return [b["text"] for row in rows for b in sorted(row, key=lambda b: b["x0"])]
