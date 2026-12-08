"""Telegram intake: every incoming message becomes exactly one ticket.

Reliability: tickets are inserted with the Telegram update_id as a unique key and the
polling offset is saved in the SAME transaction. If the process dies before commit,
Telegram re-delivers the updates and the unique key drops duplicates -> no message lost,
none recorded twice. Attachments are never downloaded (safe file handling); such
messages go to a person.
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.auth.security import now
from app.models import TelegramLink, TelegramState, Ticket, TicketEvent
from app.privacy.masker import Masker
from app.telegram.client import get_updates

log = logging.getLogger("telegram.intake")
MAX_TEXT = 4000


def _offset(db: Session) -> int | None:
    st = db.get(TelegramState, "offset")
    return int(st.value) if st else None


def store_update(db: Session, upd: dict, masker: Masker) -> int | None:
    """Insert one update as a ticket. Returns ticket id, or None if already stored / not a message."""
    msg = upd.get("message") or upd.get("edited_message")
    if not msg or "chat" not in msg:
        return None
    chat_id = int(msg["chat"]["id"])
    text = msg.get("text")
    attachment = text is None
    if attachment:
        text = "[non-text message: attachment not opened]"
    text = text[:MAX_TEXT]
    link = db.scalar(select(TelegramLink).where(TelegramLink.chat_id == chat_id, TelegramLink.active.is_(True)))
    ts = now()
    res = db.execute(pg_insert(Ticket).values(
        update_id=int(upd["update_id"]), chat_id=chat_id, message_id=msg.get("message_id"),
        party_id=link.party_id if link else None, linked=bool(link), status="New",
        text_raw=text, text_masked=masker.mask(text).text, created_at=ts, updated_at=ts,
        context={"attachment": attachment},
    ).on_conflict_do_nothing(index_elements=["update_id"]).returning(Ticket.id))
    tid = res.scalar()
    if tid:
        db.add(TicketEvent(ticket_id=tid, ts=ts, event="received", to_status="New",
                           details={"linked": bool(link), "attachment": attachment}))
    return tid


def poll_once(db: Session, masker: Masker, timeout: int = 5) -> list[int]:
    updates = get_updates(_offset(db), timeout=timeout)
    created = []
    for upd in updates:
        tid = store_update(db, upd, masker)
        if tid:
            created.append(tid)
    if updates:
        new_off = str(max(int(u["update_id"]) for u in updates) + 1)
        st = db.get(TelegramState, "offset")
        if st:
            st.value = new_off
        else:
            db.add(TelegramState(key="offset", value=new_off))
    masker.vault.flush(db)
    db.commit()   # tickets + offset together
    return created
