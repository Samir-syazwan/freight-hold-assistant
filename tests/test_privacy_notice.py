"""The first reply a chat receives carries the Telegram privacy notice; later replies do not."""
import time

from sqlalchemy import delete

from app import models as M
from app.agent import templates
from app.agent.pipeline import _add_privacy_notice
from app.auth.security import now
from app.db import SessionLocal

CHAT = 799999991


def _t(db, uid, **kw):
    t = M.Ticket(update_id=uid, chat_id=CHAT, linked=False, text_raw="Why is my container held?",
                 text_masked="Why is my container held?", created_at=now(), updated_at=now(), **kw)
    db.add(t)
    db.flush()
    return t


def test_notice_only_on_first_reply():
    base = -800000 - int(time.time()) % 100000
    with SessionLocal.begin() as db:
        try:
            first = _t(db, base, status="Pending review", draft_text="Hello.")
            _add_privacy_notice(db, first)
            assert first.draft_text.endswith(templates.PRIVACY_NOTICE["en"])
            _add_privacy_notice(db, first)                       # never added twice
            assert first.draft_text.count("Privacy note") == 1
            _t(db, base - 1, status="Closed", draft_text="x", sent_at=now())   # chat already got a reply
            later = _t(db, base - 2, status="Pending review", draft_text="Hello again.")
            _add_privacy_notice(db, later)
            assert later.draft_text == "Hello again."
        finally:
            db.execute(delete(M.Ticket).where(M.Ticket.chat_id == CHAT))
