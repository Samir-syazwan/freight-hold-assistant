"""Supervisor dashboard: ticket volumes, response times, draft vs manual, common causes."""
from __future__ import annotations

import statistics
import time
from collections import Counter

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as M
from app.auth.security import require
from app.db import get_db

router = APIRouter(prefix="/api", tags=["dashboard"])
_cache: dict = {}


def _minutes(a, b):
    return round((b - a).total_seconds() / 60, 1) if a and b else None


def _job_causes(db: Session) -> dict:
    """Primary cause across all shipments (cached 10 min - the analysis is deterministic)."""
    if _cache.get("ts", 0) > time.time() - 600:
        return _cache["causes"]
    from app.analysis.engine import analyze_job
    from app.api.shipments import get_masker
    masker = get_masker(db)
    c = Counter()
    for jn in db.scalars(select(M.Job.job_no)):
        pc = analyze_job(db, jn, masker)["primary_cause"]
        c[pc["label"] if pc else "No recorded cause"] += 1
    _cache.update(ts=time.time(), causes=dict(c.most_common()))
    return _cache["causes"]


@router.get("/dashboard")
def dashboard(_: M.User = Depends(require("tickets:read_all")), db: Session = Depends(get_db)) -> dict:
    tickets = list(db.scalars(select(M.Ticket)))
    sent = [t for t in tickets if t.sent_at]
    to_sent = [m for t in sent if (m := _minutes(t.created_at, t.sent_at)) is not None]
    review = [m for t in tickets if t.approved_at and (m := _minutes(t.pending_since or t.created_at, t.approved_at)) is not None]
    manual_reasons = Counter((t.draft_meta or {}).get("reason_code") or (t.manual_reason or "").split(":")[0][:60]
                             for t in tickets if t.status == "Manual reply needed")
    ticket_causes = Counter(((t.context or {}).get("primary_cause") or {}).get("label") for t in tickets
                            if (t.context or {}).get("primary_cause"))
    draft_kinds = Counter((t.draft_meta or {}).get("kind") or (t.draft_meta or {}).get("template")
                          for t in tickets if t.draft_text)
    return {
        "tickets_total": len(tickets),
        "by_status": dict(Counter(t.status for t in tickets)),
        "drafted": sum(1 for t in tickets if t.draft_text), "manual": sum(1 for t in tickets if t.manual_reason),
        "draft_kinds": dict(draft_kinds), "edited_before_approval": sum(1 for t in tickets if t.edited),
        "minutes_received_to_sent": {"median": statistics.median(to_sent) if to_sent else None,
                                     "max": max(to_sent) if to_sent else None, "n": len(to_sent)},
        "minutes_waiting_for_review": {"median": statistics.median(review) if review else None, "n": len(review)},
        "manual_reasons": dict(manual_reasons.most_common()),
        "ticket_causes": dict(ticket_causes.most_common()),
        "shipment_causes": _job_causes(db),
    }


@router.get("/traces")
def traces(limit: int = 100, user: M.User = Depends(require("kb:search")), db: Session = Depends(get_db)) -> dict:
    """AI call traces (no personal data): per prompt version - calls, invalid/error rates, latency."""
    from fastapi import HTTPException
    from app.auth.security import has
    if not (has(user, "audit:read_all") or has(user, "tickets:read_all")):
        raise HTTPException(403, "Your role is not allowed to do this")
    rows = list(db.scalars(select(M.AiTrace).order_by(M.AiTrace.id.desc()).limit(min(limit, 1000))))
    by = {}
    for t in rows:
        b = by.setdefault(t.prompt_version or "-", {"calls": 0, "ok": 0, "invalid": 0, "error": 0, "busy": 0,
                                                    "circuit_open": 0, "seconds": []})
        b["calls"] += 1
        b[t.outcome] = b.get(t.outcome, 0) + 1
        if t.seconds:
            b["seconds"].append(t.seconds)
    for b in by.values():
        sec = b.pop("seconds")
        b["median_seconds"] = statistics.median(sec) if sec else None
    return {"by_prompt_version": by, "recent": [
        {"id": t.id, "ts": t.ts.isoformat(), "model": t.model, "prompt_version": t.prompt_version, "prompt_sha": t.prompt_sha,
         "outcome": t.outcome, "error": t.error, "validation_errors": t.validation_errors, "tokens_in": t.tokens_in,
         "tokens_out": t.tokens_out, "seconds": t.seconds, "ticket_id": t.ticket_id} for t in rows]}
