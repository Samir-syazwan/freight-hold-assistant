"""Extract/OCR every PDF once and cache page text in `document_pages` (keyed by file hash).

Usage: PYTHONPATH=src python -m app.docs.cache [--force]
"""
from __future__ import annotations

import logging
import sys
import time

from sqlalchemy import delete, select

from app.config import get_settings
from app.db import SessionLocal, init_db
from app.docs.extract import PageText, extract_pdf, sha256_file
from app.models import DocumentPage

log = logging.getLogger("docs.cache")


def load_pages(db, file_name: str, sha: str) -> list[PageText] | None:
    rows = db.scalars(select(DocumentPage).where(DocumentPage.file_sha256 == sha)
                      .order_by(DocumentPage.page_no)).all()
    return [PageText.from_json(r.page_json) for r in rows] or None


def build_cache(force: bool = False) -> dict:
    init_db()
    folder = get_settings().exports_dir / "documents"
    stats = {"files": 0, "cached": 0, "extracted": 0, "ocr_pages": 0, "seconds": 0.0}
    t0 = time.time()
    for path in sorted(folder.glob("*.pdf")):
        stats["files"] += 1
        sha = sha256_file(path)
        with SessionLocal.begin() as db:
            if force:
                db.execute(delete(DocumentPage).where(DocumentPage.file_sha256 == sha))
            elif load_pages(db, path.name, sha):
                stats["cached"] += 1
                continue
            try:
                pages = extract_pdf(path)
            except Exception as exc:  # corrupt/unsafe file: skip, keep going
                log.warning("extract failed %s: %s", path.name, type(exc).__name__)
                continue
            for p in pages:
                stats["ocr_pages"] += p.method == "ocr"
                db.add(DocumentPage(file_name=path.name, file_sha256=sha, page_no=p.page_no,
                                    method=p.method, rotation=p.rotation, dpi=p.dpi,
                                    mean_conf=p.mean_conf, page_json=p.to_json()))
            stats["extracted"] += 1
        if stats["extracted"] and stats["extracted"] % 25 == 0:
            log.info("progress %s", stats)
    stats["seconds"] = round(time.time() - t0, 1)
    return stats


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print(build_cache(force="--force" in sys.argv))
