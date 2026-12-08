"""Document review queue (shipments:read - operations executives and supervisors).

Documents that could not be linked to a job, and mismatches the OCR could not decide (`ocr_uncertain`),
go to a person instead of being guessed. Staff can link a document to a job, or confirm / dismiss an
uncertain mismatch. Every change is audited and invalidates cached shipment analyses.
Text shown is masked; ID-card copies are listed but their text is withheld.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as M
from app.auth.audit import audit
from app.auth.security import require
from app.db import get_db

router = APIRouter(prefix="/api/documents", tags=["documents"])


class LinkIn(BaseModel):
    job_no: str = Field(pattern=r"^(IM|EX)\d{6}$")


class DecideIn(BaseModel):
    decision: str = Field(pattern=r"^(confirm|dismiss)$")


def _invalidate() -> None:
    from app.infra.kv import cache_bump
    cache_bump("analysis")


@router.get("/review")
def review_queue(request: Request, user: M.User = Depends(require("shipments:read")), db: Session = Depends(get_db)) -> dict:
    unlinked = [{"id": d.id, "file": d.file_name, "pages": f"{d.page_from + 1}-{d.page_to + 1}", "doc_type": d.doc_type,
                 "method": d.method, "ocr_confidence": round(d.mean_conf, 2), "sensitive": d.is_sensitive,
                 "note": d.link_note, "masked_text": "" if d.is_sensitive else (d.masked_text or "")[:800]}
                for d in db.scalars(select(M.Document).where(M.Document.job_no.is_(None)).order_by(M.Document.id))]
    uncertain = [{"id": m.id, "job_no": m.job_no, "check": m.check, "doc_a": m.doc_a, "field_a": m.field_a,
                  "value_a": m.value_a_masked, "doc_b": m.doc_b, "field_b": m.field_b, "value_b": m.value_b_masked}
                 for m in db.scalars(select(M.DocumentMismatch).where(M.DocumentMismatch.verdict == "ocr_uncertain")
                                     .order_by(M.DocumentMismatch.job_no))]
    audit(db, user, "documents.review_view", "documents", None, "success", request,
          {"unlinked": len(unlinked), "uncertain": len(uncertain)})
    db.commit()
    return {"unlinked": unlinked, "uncertain": uncertain}


@router.post("/{doc_id}/link")
def link_document(doc_id: int, body: LinkIn, request: Request, user: M.User = Depends(require("shipments:read")),
                  db: Session = Depends(get_db)) -> dict:
    d = db.get(M.Document, doc_id)
    if d is None:
        raise HTTPException(404, "Document not found")
    if d.job_no is not None:
        raise HTTPException(409, "Document is already linked")
    if db.get(M.Job, body.job_no) is None:
        raise HTTPException(404, "Job not found")
    d.job_no, d.link_method = body.job_no, "manual"
    d.link_note = re.sub(r"\s+", " ", f"linked by staff user {user.id}")
    audit(db, user, "documents.link", "document", str(doc_id), "success", request, {"job_no": body.job_no})
    db.commit()
    _invalidate()
    return {"id": doc_id, "job_no": body.job_no}


@router.post("/mismatches/{mm_id}/decide")
def decide_mismatch(mm_id: int, body: DecideIn, request: Request, user: M.User = Depends(require("shipments:read")),
                    db: Session = Depends(get_db)) -> dict:
    m = db.get(M.DocumentMismatch, mm_id)
    if m is None:
        raise HTTPException(404, "Mismatch not found")
    if m.verdict != "ocr_uncertain":
        raise HTTPException(409, "Only uncertain mismatches can be decided here")
    m.verdict = "mismatch" if body.decision == "confirm" else "cosmetic"
    audit(db, user, "documents.mismatch_decide", "mismatch", str(mm_id), "success", request,
          {"job_no": m.job_no, "verdict": m.verdict})
    db.commit()
    _invalidate()
    return {"id": mm_id, "verdict": m.verdict}
