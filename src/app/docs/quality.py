"""OCR quality proxy (no ground truth needed): identifiers that validate.

- container numbers found in OCR text whose ISO 6346 check digit is valid
- B/L numbers found in OCR text that exist in the job system
Usage: PYTHONPATH=src python -m app.docs.quality
"""
from sqlalchemy import select

from app.db import SessionLocal
from app.docs.extract import PageText
from app.ingest.normalize import BL_RE, CNTR_RE, container_check_ok
from app.models import DocumentPage, Job


def ocr_quality() -> dict:
    with SessionLocal() as db:
        bls = {b for b in db.scalars(select(Job.bl_no)) if b}
        rows = db.scalars(select(DocumentPage).where(DocumentPage.method == "ocr")).all()
    c_ok = c_all = b_ok = b_all = low = 0
    for r in rows:
        p = PageText.from_json(r.page_json)
        low += p.mean_conf < 0.85
        for m in CNTR_RE.finditer(p.text):
            c_all += 1; c_ok += container_check_ok(f"{m[1].upper()}{m[2]}{m[3]}")
        for m in BL_RE.finditer(p.text):
            b_all += 1; b_ok += f"{m[1].upper()}{m[2]}" in bls
    return {"ocr_pages": len(rows), "pages_conf_below_0.85": low,
            "containers_valid": f"{c_ok}/{c_all}", "bl_in_job_system": f"{b_ok}/{b_all}"}


if __name__ == "__main__":
    print(ocr_quality())
