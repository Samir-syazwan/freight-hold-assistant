"""Overdue-review email reminders (README 4.5.2, POL-02 s4).

A draft waiting in 'Pending review' longer than REVIEW_REMINDER_MINUTES triggers ONE email
to the reviewer (assigned staff, or all active operations executives if unassigned) and to
the supervisors. The reminder row is unique per ticket and lives in PostgreSQL, so restarts
neither forget nor repeat it. The email contains no customer data - only the ticket number,
how long it waited and a link to the staff screen.

Usage: PYTHONPATH=src python -m app.notify.reminders [--loop]
"""
from __future__ import annotations

import logging
import smtplib
import sys
import time
from datetime import timedelta
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app import models as M
from app.auth.audit import audit
from app.auth.security import now
from app.config import get_settings

log = logging.getLogger("reminders")
MAX_ATTEMPTS = 5


def recipients(db: Session, t: M.Ticket) -> list[M.User]:
    users = list(db.scalars(select(M.User).where(M.User.is_active.is_(True), M.User.role == "supervisor")))
    if t.assigned_to:
        u = db.get(M.User, t.assigned_to)
        if u and u.is_active:
            users.append(u)
    else:
        users += list(db.scalars(select(M.User).where(M.User.is_active.is_(True), M.User.role == "ops_exec")))
    seen, out = set(), []
    for u in users:
        if u.email and u.id not in seen:
            seen.add(u.id)
            out.append(u)
    return out


def build_email(t: M.Ticket, minutes: int, to: list[str]) -> EmailMessage:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = s.smtp_from
    msg["To"] = ", ".join(to)
    msg["Subject"] = f"[Freight Hold Assistant] Ticket #{t.id} waiting for review"
    msg.set_content(
        f"Ticket #{t.id} has a drafted reply that has waited more than {minutes} minute(s) for review.\n\n"
        f"Open it here: {s.staff_ui_url}/?ticket={t.id}\n\n"
        "This message intentionally contains no customer details. Sign in to see the ticket.\n")
    return msg


def send_email(msg: EmailMessage) -> None:
    s = get_settings()
    with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=10) as smtp:   # test mailbox: no login, no TLS
        smtp.send_message(msg)


def check_reminders(db: Session, minutes: int | None = None, only_ids: list[int] | None = None) -> list[int]:
    minutes = get_settings().review_reminder_minutes if minutes is None else minutes
    cutoff = now() - timedelta(minutes=minutes)
    q = select(M.Ticket.id).where(M.Ticket.status == "Pending review", M.Ticket.pending_since <= cutoff)
    if only_ids is not None:   # tests: touch only their own tickets
        q = q.where(M.Ticket.id.in_(only_ids))
    due = db.scalars(q).all()
    for tid in due:   # claim: one row per ticket, ever
        db.execute(pg_insert(M.TicketReminder).values(ticket_id=tid, status="pending", created_at=now())
                   .on_conflict_do_nothing(index_elements=["ticket_id"]))
    db.commit()
    sent = []
    rq = select(M.TicketReminder).where(M.TicketReminder.status == "pending")
    if only_ids is not None:
        rq = rq.where(M.TicketReminder.ticket_id.in_(only_ids))
    rows = db.scalars(rq.with_for_update(skip_locked=True)).all()
    for r in rows:
        t = db.get(M.Ticket, r.ticket_id)
        if t is None or t.status != "Pending review":
            r.status, r.last_error = "failed", "ticket no longer pending"
            db.commit()
            continue
        to = recipients(db, t)
        if not to:
            r.status, r.last_error = "failed", "no recipients with an email address"
            db.commit()
            continue
        r.status, r.attempts = "sending", r.attempts + 1
        db.commit()
        try:
            send_email(build_email(t, minutes, [u.email for u in to]))
        except (OSError, smtplib.SMTPException) as exc:
            r.status = "failed" if r.attempts >= MAX_ATTEMPTS else "pending"
            r.last_error = type(exc).__name__
            db.commit()
            continue
        r.status, r.sent_at, r.recipients = "sent", now(), len(to)
        db.add(M.TicketEvent(ticket_id=t.id, ts=now(), event="reminder_sent", from_status=t.status, to_status=t.status,
                             details={"recipients": len(to), "minutes": minutes}))
        audit(db, None, "ticket.reminder_sent", "ticket", str(t.id), "success", None,
              {"recipients": [u.id for u in to], "minutes": minutes})
        db.commit()
        sent.append(t.id)
    return sent


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    from app.db import SessionLocal, init_db
    init_db()
    while True:
        with SessionLocal() as db:
            sent = check_reminders(db)
        if sent:
            log.info("reminders sent for tickets %s", sent)
        if "--loop" not in sys.argv:
            break
        time.sleep(30)


if __name__ == "__main__":
    main()
