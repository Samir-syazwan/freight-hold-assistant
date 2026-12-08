"""Image redaction of scanned pages (local only).

The AI never receives page images (only masked text). Redacted images exist so
staff screens and demos can show a scan without personal data:
  - ID-card pages are blacked out completely;
  - any OCR line whose text contains personal data is boxed over;
  - signature areas (next to/below 'Signed', 'signature', 'Tandatangan') are boxed over;
  - low-confidence lines (typically handwriting/stamps) are boxed over.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageDraw

from app.docs.extract import PageText, render
from app.privacy.masker import Masker
from app.privacy.ocr_filter import filter_ocr_text

SIGN_RE = re.compile(r"sign|tandatangan|t/t", re.I)
HANDWRITING_CONF = 0.80


def redact_page(pdf: Path, page: PageText, masker: Masker, is_id_card: bool,
                vocab: set[str] | None = None, dpi: int = 150) -> Image.Image:
    with pymupdf.open(pdf) as doc:
        img = render(doc[page.page_no], page.dpi or dpi)
    img = np.ascontiguousarray(np.rot90(img, page.rotation // 90))
    im = Image.fromarray(img)
    draw = ImageDraw.Draw(im)
    w, h = im.size
    if is_id_card:
        draw.rectangle([0, 0, w, h], fill="black")
        draw.text((20, 20), "ID DOCUMENT - REDACTED", fill="white")
        return im
    for ln in page.lines:
        x0, y0, x1, y1 = ln.bbox[0] * w, ln.bbox[1] * h, ln.bbox[2] * w, ln.bbox[3] * h
        masked = masker.mask(ln.text, fuzzy=True).text
        pii = masked != ln.text
        unreadable = vocab is not None and filter_ocr_text(masked, vocab)[2] > 0  # default-deny
        if pii or unreadable or ln.conf < HANDWRITING_CONF:
            draw.rectangle([x0 - 2, y0 - 2, x1 + 2, y1 + 2], fill="black")
        if SIGN_RE.search(ln.text):
            draw.rectangle([x0, y0 - 2, min(w, x1 + 0.35 * w), min(h, y1 + 0.07 * h)], fill="black")
    return im


def save_redacted(im: Image.Image, out_dir: Path, file_name: str, page_no: int) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{Path(file_name).stem}_p{page_no + 1}.png"
    im.save(p)
    return p
