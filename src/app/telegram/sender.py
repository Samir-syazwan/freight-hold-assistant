"""Sends approved replies - the only code that calls sendMessage.

Safety: re-checks that the ticket is Approved with an approver, that a linked chat still
belongs to the ticket's customer, and re-identifies only PERSON/ORG placeholders.
At-most-once: a row is marked 'sending' and committed BEFORE the API call; if the process
dies mid-send the row stays 'sending' and is never re-sent automatically (a person checks it),
so a customer is never answered twice. Network failures before Telegram accepts the message
go back to 'pending' and are retried (max 5).
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as M
from app.auth.audit import audit
from app.auth.security import now
from app.privacy.reid import reidentify
from app.privacy.vault import Vault
from app.telegram.client import TelegramError, send_message

log = logging.getLogger("telegram.sender")
MAX_ATTEMPTS = 5


def send_pending(db: Session, limit: int = 20) -> list[int]:
    sent = []
    rows = db.scalars(select(M.Outbox).where(M.Outbox.status == "pending").order_by(M.Outbox.id)
                      .limit(limit).with_for_update(skip_locked=True)).all()
    for ob in rows:
        t = db.get(M.Ticket, ob.ticket_id)
        problem = None
        if t is None or t.status != "Approved" or t.approved_by is None or not t.final_text:
            problem = "ticket not approved"
        elif t.linked:
            link = db.get(M.TelegramLink, t.chat_id)
            if link is None or not link.active or link.party_id != t.party_id:
                problem = "chat no longer linked to this customer"
        if problem:
            ob.status, ob.last_error = "failed", problem
            audit(db, None, "ticket.send_blocked", "ticket", str(ob.ticket_id), "denied", None, {"reason": problem})
            db.commit()
            continue
        text, _ = reidentify(db, Vault(), t.final_text, frozenset({"PERSON", "ORG"}))
        ob.status, ob.attempts = "sending", ob.attempts + 1
        db.commit()                                  # commit BEFORE calling Telegram (at-most-once)
        try:
            res = send_message(ob.chat_id, text)
        except TelegramError as exc:
            ob.status = "failed" if ob.attempts >= MAX_ATTEMPTS else "pending"
            ob.last_error = str(exc)[:200]
            db.commit()
            continue
        ob.status, ob.sent_at, ob.telegram_message_id = "sent", now(), res.get("message_id")
        db.add(M.TicketEvent(ticket_id=t.id, ts=now(), event="sent", from_status="Approved", to_status="Sent",
                             details={"telegram_message_id": res.get("message_id")}))
        t.status, t.sent_at, t.updated_at = "Sent", now(), now()
        audit(db, None, "ticket.sent", "ticket", str(t.id), "success", None, {"approved_by": t.approved_by})
        db.commit()
        sent.append(t.id)
    return sent
