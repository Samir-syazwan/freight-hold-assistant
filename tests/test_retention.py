"""Retention job: raw text of old finished tickets is replaced by the masked text; open tickets are kept."""
import time
from datetime import timedelta

from sqlalchemy import delete

from app import models as M
from app.auth.security import now
from app.db import SessionLocal
from app.privacy.retention import purge


def test_retention_removes_old_raw_text_only():
    base = -900000 - int(time.time()) % 100000
    old = now() - timedelta(days=400)
    with SessionLocal.begin() as db:
        rows = [M.Ticket(update_id=base - i, chat_id=799999990, linked=False, status=st, text_raw="raw 012-345 6789",
                         text_masked="raw [PHONE_x]", created_at=old, updated_at=ts)
                for i, (st, ts) in enumerate([("Closed", old), ("Pending review", old), ("Closed", now())])]
        db.add_all(rows)
        db.flush()
        ids = [r.id for r in rows]
    try:
        with SessionLocal.begin() as db:
            assert purge(db, dry_run=True)["tickets_raw_text_removed"] >= 1
            assert db.get(M.Ticket, ids[0]).text_raw == "raw 012-345 6789"   # dry run changes nothing
            res = purge(db)
        assert res["tickets_raw_text_removed"] >= 1
        with SessionLocal() as db:
            sent_old, open_old, sent_new = (db.get(M.Ticket, i) for i in ids)
            assert sent_old.text_raw == "raw [PHONE_x]"          # old finished ticket: raw text gone
            assert open_old.text_raw == "raw 012-345 6789"       # open ticket: kept for the reviewer
            assert sent_new.text_raw == "raw 012-345 6789"       # recent ticket: kept
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(M.Ticket).where(M.Ticket.id.in_(ids)))
