"""Admin: users and roles, procedure documents. Audit log access for admin/supervisor."""
from __future__ import annotations

import hashlib
import re
from datetime import date

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.auth.audit import audit, verify_chain
from app.auth.security import ROLES, check_password_policy, hash_password, now, require
from app.config import get_settings
from app.db import get_db
from app.models import AuditLog, ProcedureDoc, StaffSession, User

router = APIRouter(prefix="/api", tags=["admin"])


# --- users -------------------------------------------------------------------------------
class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    display_name: str = Field(min_length=2, max_length=80)
    email: EmailStr | None = None
    role: str = Field(pattern="^(ops_exec|supervisor|admin)$")
    password: str = Field(min_length=10, max_length=200)


class UserPatch(BaseModel):
    role: str | None = Field(None, pattern="^(ops_exec|supervisor|admin)$")
    is_active: bool | None = None
    password: str | None = Field(None, min_length=10, max_length=200)
    email: EmailStr | None = None


def _out(u: User) -> dict:
    return {"id": u.id, "username": u.username, "display_name": u.display_name, "email": u.email,
            "role": u.role, "is_active": u.is_active}


@router.get("/admin/users")
def list_users(_: User = Depends(require("users:manage")), db: Session = Depends(get_db)) -> list[dict]:
    return [_out(u) for u in db.scalars(select(User).order_by(User.id))]


@router.post("/admin/users", status_code=201)
def create_user(body: UserIn, request: Request, actor: User = Depends(require("users:manage")),
                db: Session = Depends(get_db)) -> dict:
    check_password_policy(body.password)
    if db.scalar(select(User).where(User.username == body.username)):
        raise HTTPException(409, "Username already exists")
    u = User(username=body.username, display_name=body.display_name, email=body.email, role=body.role,
             password_hash=hash_password(body.password), created_at=now())
    db.add(u)
    db.flush()
    audit(db, actor, "user.create", "user", str(u.id), "success", request, {"role": u.role})
    db.commit()
    return _out(u)


@router.patch("/admin/users/{user_id}")
def patch_user(user_id: int, body: UserPatch, request: Request, actor: User = Depends(require("users:manage")),
               db: Session = Depends(get_db)) -> dict:
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(404, "User not found")
    if u.id == actor.id and (body.role not in (None, actor.role) or body.is_active is False):
        raise HTTPException(400, "Admins cannot change their own role or disable themselves")
    changes = {}
    if body.role and body.role != u.role:
        changes["role"] = [u.role, body.role]; u.role = body.role
    if body.is_active is not None and body.is_active != u.is_active:
        changes["is_active"] = body.is_active; u.is_active = body.is_active
    if body.email is not None:
        u.email = body.email; changes["email"] = "changed"
    if body.password:
        check_password_policy(body.password)
        u.password_hash = hash_password(body.password); changes["password"] = "reset"
    if changes.get("role") or changes.get("is_active") is False or "password" in changes:
        db.execute(update(StaffSession).where(StaffSession.user_id == u.id).values(revoked=True))  # force re-login
    audit(db, actor, "user.update", "user", str(u.id), "success", request, changes)
    db.commit()
    return _out(u)


# --- audit log ---------------------------------------------------------------------------
@router.get("/audit")
def read_audit(request: Request, limit: int = Query(100, ge=1, le=1000), action: str | None = Query(None, max_length=60),
               user: User = Depends(require("kb:search")), db: Session = Depends(get_db)) -> dict:
    """Admins see everything; supervisors see approval/ticket/re-identification history only."""
    from app.auth.security import has
    q = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if has(user, "audit:read_all"):
        pass
    elif has(user, "audit:read_approvals"):
        q = q.where(AuditLog.action.like("ticket.%") | AuditLog.action.like("privacy.%"))
    else:
        audit(db, user, "access.denied", "endpoint", "/api/audit", "denied", request, {"permission": "audit:read"})
        db.commit()
        raise HTTPException(403, "Your role is not allowed to do this")
    if action:
        q = q.where(AuditLog.action == action)
    rows = db.scalars(q).all()
    return {"chain": verify_chain(db), "entries": [
        {"id": e.id, "ts": e.ts.isoformat(), "actor": e.actor_username, "role": e.actor_role, "action": e.action,
         "resource": f"{e.resource_type}:{e.resource_id}", "outcome": e.outcome, "details": e.details} for e in rows]}


# --- procedure documents -------------------------------------------------------------------
PDF_MAGIC = b"%PDF-"
MAX_UPLOAD = 10 * 1024 * 1024
CODE_RE = r"^[A-Z]{3}(-[A-Z]{3})?-\d{2}$"


@router.get("/admin/procedures")
def list_procedures(_: User = Depends(require("procedures:manage")), db: Session = Depends(get_db)) -> list[dict]:
    return [{"doc_code": p.doc_code, "version": p.version, "title": p.title, "effective_date": p.effective_date,
             "status": p.status, "file": p.file, "source": p.source}
            for p in db.scalars(select(ProcedureDoc).order_by(ProcedureDoc.doc_code, ProcedureDoc.version))]


@router.post("/admin/procedures", status_code=201)
async def upload_procedure(request: Request, background: BackgroundTasks,
                           doc_code: str = Form(..., pattern=CODE_RE), version: str = Form(..., pattern=r"^\d{1,3}$"),
                           title: str = Form(..., min_length=3, max_length=120),
                           effective_date: date = Form(...), file: UploadFile = File(...),
                           actor: User = Depends(require("procedures:manage")), db: Session = Depends(get_db)) -> dict:
    """Add a new current version. Safe file handling: size limit, PDF magic bytes, PDF must
    open, server-chosen file name (client name ignored), stored outside the web root.
    The previous current version becomes Superseded; the index is rebuilt in the background."""
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "File too large (max 10 MB)")
    if not data.startswith(PDF_MAGIC):
        raise HTTPException(415, "Only PDF files are accepted")
    try:
        import pymupdf
        with pymupdf.open(stream=data, filetype="pdf") as d:
            if d.page_count == 0 or d.needs_pass:
                raise ValueError
    except Exception:
        raise HTTPException(415, "File is not a readable PDF")
    if db.scalar(select(ProcedureDoc).where(ProcedureDoc.doc_code == doc_code, ProcedureDoc.version == version)):
        raise HTTPException(409, "This version already exists")
    safe_title = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:40]
    name = f"{doc_code}_v{version}_{safe_title}.pdf"
    folder = get_settings().data_dir / "procedures_uploaded"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(data)
    prev = db.scalars(select(ProcedureDoc).where(ProcedureDoc.doc_code == doc_code, ProcedureDoc.status == "Current")).all()
    for p in prev:
        p.status = "Superseded"
    db.add(ProcedureDoc(doc_code=doc_code, version=version, title=title, effective_date=effective_date.strftime("%d/%m/%Y"),
                        status="Current", file=name, path=str(path), source="upload", uploaded_by=actor.id,
                        sha256=hashlib.sha256(data).hexdigest()))
    audit(db, actor, "procedure.upload", "procedure", f"{doc_code} v{version}", "success", request,
          {"superseded": [p.version for p in prev], "bytes": len(data)})
    db.commit()
    from app.rag.index import build
    background.add_task(build)
    return {"doc_code": doc_code, "version": version, "file": name, "superseded": [p.version for p in prev],
            "reindex": "started"}


# --- Telegram chat links (admin only) -------------------------------------------------------
from app.models import Party, TelegramLink  # noqa: E402


class LinkIn(BaseModel):
    chat_id: int = Field(gt=0)
    party_id: str = Field(pattern=r"^P\d{4}$")


@router.get("/admin/telegram-links")
def list_links(_: User = Depends(require("telegram:link")), db: Session = Depends(get_db)) -> list[dict]:
    return [{"chat_id": l.chat_id, "party_id": l.party_id, "active": l.active, "linked_at": l.linked_at.isoformat()}
            for l in db.scalars(select(TelegramLink).order_by(TelegramLink.chat_id))]


def _link(db: Session, chat_id: int, party_id: str, actor: User) -> TelegramLink:
    if db.get(Party, party_id) is None:
        raise HTTPException(404, "Unknown customer (party)")
    l = db.get(TelegramLink, chat_id)
    if l:
        l.party_id, l.active, l.linked_by, l.linked_at = party_id, True, actor.id, now()
    else:
        l = TelegramLink(chat_id=chat_id, party_id=party_id, active=True, linked_by=actor.id, linked_at=now())
        db.add(l)
    return l


@router.post("/admin/telegram-links", status_code=201)
def link_chat(body: LinkIn, request: Request, actor: User = Depends(require("telegram:link")),
              db: Session = Depends(get_db)) -> dict:
    _link(db, body.chat_id, body.party_id, actor)
    audit(db, actor, "telegram.link", "chat", "chat:" + str(body.chat_id)[-4:], "success", request, {"party_id": body.party_id})
    db.commit()
    return {"chat_id": body.chat_id, "party_id": body.party_id, "active": True}


@router.delete("/admin/telegram-links/{chat_id}")
def unlink_chat(chat_id: int, request: Request, actor: User = Depends(require("telegram:link")),
                db: Session = Depends(get_db)) -> dict:
    l = db.get(TelegramLink, chat_id)
    if l is None:
        raise HTTPException(404, "Not linked")
    l.active = False
    audit(db, actor, "telegram.unlink", "chat", "chat:" + str(chat_id)[-4:], "success", request, {"party_id": l.party_id})
    db.commit()
    return {"chat_id": chat_id, "active": False}


@router.post("/admin/telegram-links/import")
def import_links(request: Request, actor: User = Depends(require("telegram:link")), db: Session = Depends(get_db)) -> dict:
    """Admin imports the verified chat list from company_files/telegram_contacts.csv."""
    import csv
    path = get_settings().company_files_dir / "telegram_contacts.csv"
    n = skipped = 0
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if db.get(Party, r["party_id"]) is None:
                skipped += 1
                continue
            _link(db, int(r["chat_id"]), r["party_id"], actor)
            n += 1
    audit(db, actor, "telegram.import_links", "chat", None, "success", request, {"linked": n, "skipped": skipped})
    db.commit()
    return {"linked": n, "skipped": skipped}
