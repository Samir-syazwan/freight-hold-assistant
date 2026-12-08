"""Background worker: poll Telegram -> create tickets -> draft -> send approved replies.

Usage: PYTHONPATH=src python -m app.telegram.worker [--once]
Runs separately from the API so slow model calls never block staff screens.
"""
from __future__ import annotations

import logging
import sys
import time

from app.agent.pipeline import process_new
from app.db import SessionLocal, init_db
from app.notify.reminders import check_reminders
from app.privacy.dictionary import build_masker
from app.telegram.client import TelegramError
from app.telegram.intake import poll_once
from app.telegram.sender import send_pending

log = logging.getLogger("worker")


def cycle(masker) -> dict:
    out = {"received": [], "processed": [], "sent": [], "reminders": []}
    with SessionLocal() as db:
        try:
            out["received"] = poll_once(db, masker, timeout=2)
        except TelegramError as exc:
            log.warning("poll failed: %s", exc)
            db.rollback()
    with SessionLocal() as db:
        out["processed"] = process_new(db, masker)
    with SessionLocal() as db:
        out["sent"] = send_pending(db)
    with SessionLocal() as db:
        try:
            out["reminders"] = check_reminders(db)
        except Exception as exc:   # e-mail problems must not stop ticket handling
            log.warning("reminders failed: %s", type(exc).__name__)
    global _last_retention
    if time.time() - _last_retention > 24 * 3600:   # once a day (and once at start-up)
        _last_retention = time.time()
        try:
            from app.privacy.retention import purge
            with SessionLocal.begin() as db:
                r = purge(db)
            if r["tickets_raw_text_removed"] or r["ai_traces_deleted"]:
                log.info("retention: %s", r)
        except Exception as exc:
            log.warning("retention failed: %s", type(exc).__name__)
    return out


_last_retention = 0.0


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    init_db()
    with SessionLocal() as db:
        masker = build_masker(db)
    once = "--once" in sys.argv
    while True:
        r = cycle(masker)
        if any(r.values()):
            log.info("received=%s processed=%s sent=%s reminders=%s", r["received"], r["processed"], r["sent"], r["reminders"])
        if once:
            break
        time.sleep(2)


if __name__ == "__main__":
    main()
