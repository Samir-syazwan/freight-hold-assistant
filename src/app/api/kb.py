"""Knowledge-base search and cited-document access (signed-in staff only).

- GET /api/kb/search?q=...   hybrid retrieval, masked text, citations with signed page links
- GET /files/{procedures|closed_cases}/{file}?u=&exp=&sig=   the PDF; '#page=N' opens the cited page

Files are served only if listed in the DB procedure register / CASE_INDEX.csv (no path
traversal). Access needs files:procedures or files:cases - closed cases contain personal
data, so admins (who do not handle cases) cannot open them.
"""
from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.shipments import get_masker
from app.auth.audit import audit
from app.auth.links import check_signature, sign_result_links
from app.auth.security import bearer, current_user, has, require
from app.config import get_settings
from app.db import get_db
from app.models import ProcedureDoc, User
from app.privacy.masker import Masker
from app.rag.embed import EmbeddingError
from app.rag.search import search_kb

router = APIRouter(tags=["knowledge base"])
FOLDER_PERM = {"procedures": "files:procedures", "closed_cases": "files:cases"}


@lru_cache(maxsize=1)
def _case_files() -> frozenset[str]:
    path = get_settings().company_files_dir / "closed_cases" / "CASE_INDEX.csv"
    with path.open(encoding="utf-8-sig", newline="") as f:
        return frozenset(r["file"] for r in csv.DictReader(f))


def _resolve(db: Session, folder: str, file_name: str) -> Path | None:
    if folder == "procedures":
        p = db.scalar(select(ProcedureDoc).where(ProcedureDoc.file == file_name))
        return Path(p.path) if p else None
    if folder == "closed_cases" and file_name in _case_files():
        return get_settings().company_files_dir / "closed_cases" / file_name
    return None


@router.get("/api/kb/search")
def kb_search(request: Request, q: str = Query(..., min_length=3, max_length=500),
              direction: str | None = Query(None, pattern="^(IMPORT|EXPORT)$"),
              user: User = Depends(require("kb:search")), masker: Masker = Depends(get_masker),
              db: Session = Depends(get_db)) -> dict:
    try:
        res = search_kb(q, masker, direction=direction)
    except EmbeddingError:
        raise HTTPException(503, "Search is temporarily unavailable (embedding service down)")
    if not has(user, "files:cases"):
        res["cases"] = []   # admins: procedures only
    # The query text is not logged (it may contain personal data) - only its length and result.
    audit(db, user, "kb.search", "kb", None, "success", request,
          {"q_len": len(q), "no_match": res["no_match"], "procedures": [f"{p['doc_code']} s{p['section']}" for p in res["procedures"]]})
    db.commit()
    return sign_result_links(res, user.id)


@router.get("/files/{folder}/{file_name}")
def get_file(folder: str, file_name: str, request: Request, u: int | None = None, exp: int | None = None,
             sig: str | None = None, creds: HTTPAuthorizationCredentials | None = Depends(bearer),
             db: Session = Depends(get_db)) -> FileResponse:
    if folder not in FOLDER_PERM:
        raise HTTPException(404, "Not found")
    if creds is not None:
        user = current_user(request, creds, db)
    elif u is not None and exp is not None and sig and check_signature(u, folder, file_name, exp, sig):
        user = db.get(User, u)
        if user is None or not user.is_active:
            raise HTTPException(401, "Not signed in")
    else:
        raise HTTPException(401, "Not signed in or link expired")
    if not has(user, FOLDER_PERM[folder]):
        audit(db, user, "access.denied", "file", f"{folder}/{file_name}", "denied", request)
        db.commit()
        raise HTTPException(403, "Your role is not allowed to open this document")
    path = _resolve(db, folder, file_name)
    if path is None or not path.is_file():
        raise HTTPException(404, "Not found")
    audit(db, user, "file.open", "file", f"{folder}/{file_name}", "success", request)
    db.commit()
    return FileResponse(path, media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{file_name}"'})
