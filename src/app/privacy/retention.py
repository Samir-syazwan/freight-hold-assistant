"""Retention job (Privacy Design Note s8): keep raw customer text and AI traces only as long as needed.

- Finished tickets (Sent / Rejected / Closed) older than RETENTION_RAW_TEXT_DAYS: the raw customer text is
  replaced by its masked version. The masked text, the approved reply (tokens) and the audit trail stay.
- AI traces older than RETENTION_TRACE_DAYS are deleted (they hold hashes and counts only).
- Open tickets are never touched. Each run writes one audit entry with counts only.
Runs once a day from the worker, or by hand: PYTHONPATH=src python -m app.privacy.retention [--dry-run]
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app import models as M
from app.config import get_settings

FINISHED = ("Sent", "Rejected", "Closed")


def purge(db: Session, now: datetime | None = None, dry_run: bool = False) -> dict:
    s = get_settings()
    now = now or datetime.now(timezone.utc)
    raw_cut = now - timedelta(days=s.retention_raw_text_days)
    trace_cut = now - timedelta(days=s.retention_trace_days)
    raw_q = (M.Ticket.status.in_(FINISHED), M.Ticket.updated_at < raw_cut, M.Ticket.text_raw != M.Ticket.text_masked)
    res = {"raw_text_days": s.retention_raw_text_days, "trace_days": s.retention_trace_days,
           "tickets_raw_text_removed": db.scalar(select(func.count()).select_from(M.Ticket).where(*raw_q)) or 0,
           "ai_traces_deleted": db.scalar(select(func.count()).select_from(M.AiTrace).where(M.AiTrace.ts < trace_cut)) or 0,
           "dry_run": dry_run}
    if not dry_run:
        db.execute(update(M.Ticket).where(*raw_q).values(text_raw=M.Ticket.text_masked))
        db.execute(delete(M.AiTrace).where(M.AiTrace.ts < trace_cut))
        from app.auth.audit import audit
        audit(db, None, "privacy.retention", "tickets", None, "success",
              details={k: v for k, v in res.items() if k != "dry_run"}, username="system")
    return res


def main() -> None:
    from app.db import SessionLocal
    with SessionLocal.begin() as db:
        print(json.dumps(purge(db, dry_run="--dry-run" in sys.argv), indent=2))


if __name__ == "__main__":
    main()
