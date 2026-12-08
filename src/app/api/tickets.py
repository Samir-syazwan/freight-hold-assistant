"""Ticket review API. Nothing reaches a customer without a person's approval:
approve/reply create an outbox row; only the sender worker talks to Telegram, and it
re-checks the approval. Who approved, when and what was changed is stored and audited."""
from __future__ import annotations

import difflib
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import models as M
from app.auth.audit import audit
from app.auth.links import sign_result_links
from app.auth.security import current_user, has, now, require
from app.config import get_settings
from app.db import get_db
from app.ingest.normalize import find_refs

router = APIRouter(prefix="/api/tickets", tags=["tickets"])
OPEN = ("New", "Pending review", "Manual reply needed", "Rejected", "Approved")


def reminder_minutes() -> int:
    return get_settings().review_reminder_minutes


def _visible(user: M.User, t: M.Ticket) -> bool:
    return has(user, "tickets:read_all") or t.assigned_to in (None, user.id)


def _get(db: Session, tid: int, user: M.User, request: Request) -> M.Ticket:
    t = db.get(M.Ticket, tid)
    if t is None:
        raise HTTPException(404, "Ticket not found")
    if not _visible(user, t):
        audit(db, user, "access.denied", "ticket", str(tid), "denied", request, {"reason": "not_assigned"})
        db.commit()
        raise HTTPException(403, "This ticket is assigned to someone else")
    return t


def _event(db: Session, t: M.Ticket, user: M.User | None, event: str, to: str | None, details: dict | None = None):
    db.add(M.TicketEvent(ticket_id=t.id, ts=now(), actor_id=user.id if user else None, event=event,
                         from_status=t.status, to_status=to or t.status, details=details or {}))
    if to:
        t.status = to
    t.updated_at = now()
    t.version += 1


def _summary(t: M.Ticket) -> dict:
    overdue = bool(t.status == "Pending review" and t.pending_since and
                   now() - t.pending_since > timedelta(minutes=reminder_minutes()))
    return {"id": t.id, "status": t.status, "intent": t.intent, "job_no": t.job_no, "linked": t.linked,
            "assigned_to": t.assigned_to, "created_at": t.created_at.isoformat(), "overdue": overdue,
            "injection_flag": t.injection_flag, "preview": t.text_masked[:120], "version": t.version}


@router.get("")
def list_tickets(status: str | None = Query(None, max_length=24), overdue_only: bool = False,
                 user: M.User = Depends(require("tickets:read_assigned")), db: Session = Depends(get_db)) -> list[dict]:
    q = select(M.Ticket).order_by(M.Ticket.id.desc()).limit(500)
    if not has(user, "tickets:read_all"):
        q = q.where(or_(M.Ticket.assigned_to.is_(None), M.Ticket.assigned_to == user.id))
    if status:
        q = q.where(M.Ticket.status == status)
    rows = [_summary(t) for t in db.scalars(q)]
    if overdue_only:
        if not has(user, "tickets:overdue"):
            raise HTTPException(403, "Your role is not allowed to do this")
        rows = [r for r in rows if r["overdue"]]
    return rows


def pending_for(db: Session, user: M.User) -> dict | None:
    """Drafts waiting for this user's review (README 4.5.1). None for roles without tickets."""
    if not has(user, "tickets:read_assigned"):
        return None
    scope = (lambda q: q) if has(user, "tickets:read_all") else         (lambda q: q.where(or_(M.Ticket.assigned_to.is_(None), M.Ticket.assigned_to == user.id)))
    rows = [_summary(t) for t in db.scalars(scope(select(M.Ticket).where(M.Ticket.status == "Pending review")))]
    manual = len(list(db.scalars(scope(select(M.Ticket.id).where(M.Ticket.status == "Manual reply needed")))))
    return {"pending_review": len(rows), "overdue": sum(r["overdue"] for r in rows), "manual": manual,
            "ticket_ids": [r["id"] for r in rows][:50]}


@router.get("/handlers")
def handlers(_: M.User = Depends(require("tickets:reassign")), db: Session = Depends(get_db)) -> list[dict]:
    """Staff who can be assigned tickets (for the supervisor's reassign control)."""
    return [{"id": u.id, "display_name": u.display_name, "role": u.role}
            for u in db.scalars(select(M.User).where(M.User.is_active.is_(True), M.User.role.in_(["ops_exec", "supervisor"]))
                                .order_by(M.User.display_name))]


@router.get("/pending-count")
def pending_count(user: M.User = Depends(require("tickets:read_assigned")), db: Session = Depends(get_db)) -> dict:
    return pending_for(db, user)


@router.get("/{tid}")
def get_ticket(tid: int, request: Request, user: M.User = Depends(require("tickets:read_assigned")),
               db: Session = Depends(get_db)) -> dict:
    t = _get(db, tid, user, request)
    events = [{"ts": e.ts.isoformat(), "actor_id": e.actor_id, "event": e.event, "from": e.from_status,
               "to": e.to_status, "details": e.details}
              for e in db.scalars(select(M.TicketEvent).where(M.TicketEvent.ticket_id == tid).order_by(M.TicketEvent.id))]
    audit(db, user, "ticket.view", "ticket", str(tid), "success", request)
    db.commit()
    out = {**_summary(t), "customer_text_masked": t.text_masked, "draft_text": t.draft_text, "draft_sources": t.draft_sources,
           "draft_meta": t.draft_meta, "manual_reason": t.manual_reason, "context": t.context, "final_text": t.final_text,
           "edited": t.edited, "edit_diff": t.edit_diff, "approved_by": t.approved_by,
           "approved_at": t.approved_at.isoformat() if t.approved_at else None, "reject_reason": t.reject_reason,
           "sent_at": t.sent_at.isoformat() if t.sent_at else None, "events": events}
    return sign_result_links(out, user.id)


class ApproveIn(BaseModel):
    version: int
    text: str | None = Field(None, min_length=10, max_length=3500)   # edited text; omit to approve the draft as is


class RejectIn(BaseModel):
    version: int
    reason: str = Field(min_length=3, max_length=500)


class ReplyIn(BaseModel):
    version: int
    text: str = Field(min_length=10, max_length=3500)


class AssignIn(BaseModel):
    version: int
    user_id: int


def _check_version(t: M.Ticket, v: int):
    if t.version != v:
        raise HTTPException(409, "The ticket changed since you opened it - reload and try again")


def _guard_disclosure(db: Session, t: M.Ticket, text: str) -> None:
    """Block shipment details going to the wrong customer, whoever wrote the text."""
    refs = find_refs(text)
    mentioned = set(refs["job"]) | set(refs["bl"]) | set(refs["container"])
    if not mentioned:
        return
    if not t.linked or not t.party_id:
        raise HTTPException(422, "This chat is not linked to a customer: the reply must not contain shipment references")
    from app.analysis.engine import resolve_jobs
    for ref in mentioned:
        for j in resolve_jobs(db, ref):
            job = db.get(M.Job, j)
            if job and job.party_id != t.party_id:
                raise HTTPException(422, f"Reference {ref} does not belong to this customer")
        if not resolve_jobs(db, ref):
            raise HTTPException(422, f"Reference {ref} is unknown")


def _queue(db: Session, t: M.Ticket, user: M.User, text: str, request: Request, how: str):
    t.final_text, t.approved_by, t.approved_at = text, user.id, now()
    _event(db, t, user, how, "Approved", {"edited": t.edited})
    db.add(M.Outbox(ticket_id=t.id, chat_id=t.chat_id, created_at=now()))
    audit(db, user, f"ticket.{how}", "ticket", str(t.id), "success", request, {"edited": t.edited, "job_no": t.job_no})


@router.post("/{tid}/approve")
def approve(tid: int, body: ApproveIn, request: Request, user: M.User = Depends(require("tickets:approve")),
            db: Session = Depends(get_db)) -> dict:
    t = _get(db, tid, user, request)
    _check_version(t, body.version)
    if t.status != "Pending review" or not t.draft_text:
        raise HTTPException(409, f"Only a drafted ticket in 'Pending review' can be approved (status: {t.status})")
    text = body.text if body.text is not None else t.draft_text
    _guard_disclosure(db, t, text)
    if text.strip() != t.draft_text.strip():
        t.edited = True
        t.edit_diff = "\n".join(difflib.unified_diff(t.draft_text.splitlines(), text.splitlines(), "draft", "approved", lineterm=""))
    _queue(db, t, user, text, request, "approve")
    db.commit()
    return _summary(t)


@router.post("/{tid}/reject")
def reject(tid: int, body: RejectIn, request: Request, user: M.User = Depends(require("tickets:reject")),
           db: Session = Depends(get_db)) -> dict:
    t = _get(db, tid, user, request)
    _check_version(t, body.version)
    if t.status != "Pending review":
        raise HTTPException(409, f"Only a ticket in 'Pending review' can be rejected (status: {t.status})")
    t.rejected_by, t.rejected_at, t.reject_reason = user.id, now(), body.reason
    _event(db, t, user, "reject", "Rejected", {})
    audit(db, user, "ticket.reject", "ticket", str(t.id), "success", request)
    db.commit()
    return _summary(t)


@router.post("/{tid}/reply")
def manual_reply(tid: int, body: ReplyIn, request: Request, user: M.User = Depends(require("tickets:reply")),
                 db: Session = Depends(get_db)) -> dict:
    """A person writes the reply (manual hand-over or after rejecting a draft). Writing it is the approval."""
    t = _get(db, tid, user, request)
    _check_version(t, body.version)
    if t.status not in ("Manual reply needed", "Rejected", "Pending review"):
        raise HTTPException(409, f"Cannot reply to a ticket in status {t.status}")
    _guard_disclosure(db, t, body.text)
    if t.draft_text:
        t.edited = True
        t.edit_diff = "\n".join(difflib.unified_diff(t.draft_text.splitlines(), body.text.splitlines(), "draft", "approved", lineterm=""))
    _queue(db, t, user, body.text, request, "manual_reply")
    db.commit()
    return _summary(t)


@router.post("/{tid}/claim")
def claim(tid: int, request: Request, user: M.User = Depends(require("tickets:approve")), db: Session = Depends(get_db)) -> dict:
    t = _get(db, tid, user, request)
    if t.assigned_to not in (None, user.id):
        raise HTTPException(409, "Already assigned")
    t.assigned_to = user.id
    _event(db, t, user, "claim", None, {"assigned_to": user.id})
    audit(db, user, "ticket.claim", "ticket", str(t.id), "success", request)
    db.commit()
    return _summary(t)


@router.post("/{tid}/assign")
def assign(tid: int, body: AssignIn, request: Request, user: M.User = Depends(require("tickets:reassign")),
           db: Session = Depends(get_db)) -> dict:
    t = _get(db, tid, user, request)
    _check_version(t, body.version)
    target = db.get(M.User, body.user_id)
    if target is None or not target.is_active or not has(target, "tickets:approve"):
        raise HTTPException(422, "Target user cannot handle tickets")
    old = t.assigned_to
    t.assigned_to = target.id
    _event(db, t, user, "reassign", None, {"from": old, "to": target.id})
    audit(db, user, "ticket.reassign", "ticket", str(t.id), "success", request, {"from": old, "to": target.id})
    db.commit()
    return _summary(t)


@router.post("/{tid}/close")
def close(tid: int, request: Request, user: M.User = Depends(require("tickets:reply")), db: Session = Depends(get_db)) -> dict:
    t = _get(db, tid, user, request)
    if t.status == "Approved":
        raise HTTPException(409, "Reply is queued for sending; close after it is sent")
    _event(db, t, user, "close", "Closed", {})
    audit(db, user, "ticket.close", "ticket", str(t.id), "success", request)
    db.commit()
    return _summary(t)
