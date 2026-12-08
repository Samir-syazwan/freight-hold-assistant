"""Measured 'after' times for the time-saved estimate, from real tickets (no personal data printed).

Per approved ticket:
  machine   = created_at -> pending_since (intake, ownership check, analysis, draft, validation)
  review    = reviewer's first `ticket.view` (audit log) -> approved_at (reading, checking, editing, approving)
  send      = approved_at -> sent_at (outbox)
Usage: PYTHONPATH=src python -m app.eval.timing [--since 2026-12-08] -> logs/timing_measured.json
"""
from __future__ import annotations

import argparse
import json
import statistics
from datetime import datetime, timezone

from sqlalchemy import select

from app import models as M
from app.config import PROJECT_ROOT
from app.db import SessionLocal


def _med(xs: list[float]) -> float | None:
    return round(statistics.median(xs), 1) if xs else None


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-01-01")
    a = ap.parse_args()
    since = datetime.fromisoformat(a.since).replace(tzinfo=timezone.utc)
    rows = []
    with SessionLocal() as db:
        for t in db.scalars(select(M.Ticket).where(M.Ticket.approved_at.isnot(None), M.Ticket.created_at >= since)):
            view = db.scalar(select(M.AuditLog.ts).where(
                M.AuditLog.action == "ticket.view", M.AuditLog.resource_id == str(t.id),
                M.AuditLog.actor_id == t.approved_by).order_by(M.AuditLog.ts).limit(1))
            rows.append({
                "ticket": t.id, "edited": t.edited, "draft_kind": (t.draft_meta or {}).get("kind") or (t.draft_meta or {}).get("template"),
                "machine_s": (t.pending_since - t.created_at).total_seconds() if t.pending_since else None,
                "review_s": (t.approved_at - view).total_seconds() if view else None,
                "send_s": (t.sent_at - t.approved_at).total_seconds() if t.sent_at else None})
    res = {"since": a.since, "approved_tickets": len(rows),
           "median_machine_seconds": _med([r["machine_s"] for r in rows if r["machine_s"] is not None]),
           "median_review_seconds": _med([r["review_s"] for r in rows if r["review_s"] is not None]),
           "median_send_seconds": _med([r["send_s"] for r in rows if r["send_s"] is not None]),
           "rows": rows}
    (PROJECT_ROOT / "logs" / "timing_measured.json").write_text(json.dumps(res, indent=2))
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}, indent=2))


if __name__ == "__main__":
    main()
