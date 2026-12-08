"""Prove image redaction works: OCR the redacted PNGs again and scan for personal data.

Usage: PYTHONPATH=src python -m app.docs.verify_redaction [N]
Checks every ID-card page plus N other redacted pages (default 30). Any readable
known name/address (fuzzy), phone, e-mail or NRIC counts as a leak.
Writes logs/redaction_verify_report.json (counts and file names only).
"""
from __future__ import annotations

import json
import random
import sys

import numpy as np
from PIL import Image
from sqlalchemy import select

from app import models as M
from app.config import PROJECT_ROOT, get_settings
from app.db import SessionLocal
from app.docs.extract import _ocr_lines
from app.privacy.dictionary import known_pii_values
from app.privacy.leaktest import fuzzy_hits
from app.privacy.masker import EMAIL_RE, NRIC_RE, PHONE_RE
from app.privacy.ocr_filter import FUZZY_PHONE_RE


def main(n: int = 30) -> dict:
    out_dir = get_settings().data_dir / "redacted"
    with SessionLocal() as db:
        known = known_pii_values(db)
        id_pages = {f"{d.file_name[:-4]}_p{p + 1}.png" for d in db.scalars(select(M.Document).where(M.Document.is_sensitive))
                    for p in range(d.page_from, d.page_to + 1)}
    pngs = sorted(p.name for p in out_dir.glob("*.png"))
    others = [p for p in pngs if p not in id_pages]
    random.Random(42).shuffle(others)
    sample = sorted(id_pages & set(pngs)) + others[:n]
    values = [v for t in ("PERSON", "ADDRESS", "ORG") for v in known[t] if len(v) >= 8]
    leaks, id_text_lines = [], 0
    for name in sample:
        lines = _ocr_lines(np.array(Image.open(out_dir / name).convert("RGB")))
        text = "\n".join(l.text for l in lines)
        if name in id_pages:
            id_text_lines += max(0, len(lines) - 1)  # only the 'REDACTED' banner may be readable
        hit = (EMAIL_RE.search(text) or PHONE_RE.search(text) or NRIC_RE.search(text)
               or FUZZY_PHONE_RE.sub("#P#", text) != text or fuzzy_hits(text, values))
        if hit:
            leaks.append(name)
    report = {"redacted_pages": len(pngs), "checked": len(sample), "id_card_pages_checked": len(id_pages & set(pngs)),
              "readable_lines_on_id_pages": id_text_lines, "pages_with_readable_pii": len(leaks), "leak_pages": leaks}
    (PROJECT_ROOT / "logs" / "redaction_verify_report.json").write_text(json.dumps(report, indent=2))
    return report


if __name__ == "__main__":
    r = main(int(sys.argv[1]) if len(sys.argv) > 1 else 30)
    print(json.dumps(r, indent=2))
    sys.exit(1 if r["pages_with_readable_pii"] or r["readable_lines_on_id_pages"] else 0)
