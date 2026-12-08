"""Trace every model call (own short transaction; tracing must never break the request)."""
from __future__ import annotations

import logging

from app.auth.security import now

log = logging.getLogger("trace")
FIELDS = {"model", "prompt_version", "prompt_sha", "input_sha", "outcome", "error", "validation_errors",
          "tokens_in", "tokens_out", "seconds", "ticket_id"}


def record(data: dict) -> int | None:
    from app.db import SessionLocal
    from app.models import AiTrace
    try:
        with SessionLocal.begin() as db:
            t = AiTrace(ts=now(), **{k: v for k, v in data.items() if k in FIELDS})
            db.add(t)
            db.flush()
            return t.id
    except Exception as exc:   # pragma: no cover - tracing is best effort
        log.warning("trace failed: %s", type(exc).__name__)
        return None


def update(trace_id: int | None, **fields) -> None:
    if not trace_id:
        return
    from app.db import SessionLocal
    from app.models import AiTrace
    try:
        with SessionLocal.begin() as db:
            t = db.get(AiTrace, trace_id)
            for k, v in fields.items():
                if k in FIELDS:
                    setattr(t, k, v)
    except Exception as exc:   # pragma: no cover
        log.warning("trace update failed: %s", type(exc).__name__)
