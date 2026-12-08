"""Shipment analysis API (shipments:read - operations executives and supervisors).
Output is masked (vault tokens); staff use /api/reidentify to see real names."""
from __future__ import annotations

import re
import threading

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from sqlalchemy.orm import Session

from app.analysis.engine import analyze_job, resolve_jobs
from app.auth.audit import audit
from app.auth.links import sign_result_links
from app.auth.security import require
from app.db import get_db
from app.models import User
from app.privacy.dictionary import build_masker
from app.privacy.masker import Masker

router = APIRouter(prefix="/api/shipments", tags=["shipments"])
REF_RE = r"^[A-Za-z0-9 \-]{6,20}$"   # job no., B/L or container; anything else is rejected

_masker: Masker | None = None
_lock = threading.Lock()


def get_masker(db: Session = Depends(get_db)) -> Masker:
    global _masker
    with _lock:
        if _masker is None:
            _masker = build_masker(db)
    return _masker


def reset_masker() -> None:
    """Call after re-ingestion so new identities are masked."""
    global _masker
    with _lock:
        _masker = None


@router.get("/{ref}/analysis")
def shipment_analysis(request: Request, ref: str = Path(..., pattern=REF_RE, description="Job, B/L or container number"),
                      user: User = Depends(require("shipments:read")),
                      db: Session = Depends(get_db), masker: Masker = Depends(get_masker)) -> dict:
    jobs = resolve_jobs(db, re.sub(r"\s+", " ", ref.strip()))
    if not jobs:
        audit(db, user, "shipment.view", "shipment", None, "failure", request, {"reason": "not_found"})
        db.commit()
        raise HTTPException(404, "No shipment found for this reference")
    if len(jobs) > 1:
        # Never guess between shipments sharing a container number.
        return {"ref": ref, "ambiguous": True, "candidates": jobs}
    result = analyze_job(db, jobs[0], masker)
    masker.vault.flush(db)
    audit(db, user, "shipment.view", "shipment", jobs[0], "success", request)
    db.commit()
    return sign_result_links(result, user.id)


@router.get("/{ref}/documents")
def shipment_documents(request: Request, ref: str = Path(..., pattern=REF_RE),
                       user: User = Depends(require("shipments:read")), db: Session = Depends(get_db)) -> dict:
    """Documents linked to the shipment (masked text only; ID-card copies are listed but withheld)
    and the cross-document mismatches (masked values)."""
    from sqlalchemy import select
    from app import models as M
    jobs = resolve_jobs(db, re.sub(r"\s+", " ", ref.strip()))
    if len(jobs) != 1:
        raise HTTPException(404 if not jobs else 409, "No single shipment for this reference")
    jn = jobs[0]
    docs = [{"id": d.id, "doc_type": d.doc_type, "file": d.file_name, "pages": f"{d.page_from + 1}-{d.page_to + 1}",
             "method": d.method, "ocr_confidence": d.mean_conf, "link_method": d.link_method, "sensitive": d.is_sensitive,
             "masked_text": d.masked_text[:3000]}
            for d in db.scalars(select(M.Document).where(M.Document.job_no == jn).order_by(M.Document.doc_type))]
    mm = [{"check": m.check, "verdict": m.verdict, "doc_a": m.doc_a, "field_a": m.field_a, "value_a": m.value_a_masked,
           "doc_b": m.doc_b, "field_b": m.field_b, "value_b": m.value_b_masked}
          for m in db.scalars(select(M.DocumentMismatch).where(M.DocumentMismatch.job_no == jn))]
    audit(db, user, "shipment.documents", "shipment", jn, "success", request)
    db.commit()
    return {"job_no": jn, "documents": docs, "mismatches": mm}
