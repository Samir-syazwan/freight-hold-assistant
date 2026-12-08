"""Append-only, hash-chained audit log.

- Each entry stores entry_hash = SHA-256(prev_hash + canonical entry); editing or deleting
  any row breaks the chain, which `verify_chain` detects.
- A PostgreSQL trigger rejects UPDATE and DELETE on audit_log (installed by `install_guard`).
- `details` holds ids/codes only - never names, phones or message text.
"""
from __future__ import annotations

import hashlib
import json

from fastapi import Request
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import AuditLog, User

GENESIS = "0" * 64

GUARD_SQL = """
CREATE OR REPLACE FUNCTION audit_log_no_change() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'audit_log is append-only';
END; $$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS audit_log_append_only ON audit_log;
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION audit_log_no_change();
"""
# TRUNCATE bypasses row triggers; block it too.
GUARD_TRUNCATE_SQL = """
DROP TRIGGER IF EXISTS audit_log_no_truncate ON audit_log;
CREATE TRIGGER audit_log_no_truncate BEFORE TRUNCATE ON audit_log
  FOR EACH STATEMENT EXECUTE FUNCTION audit_log_no_change();
"""


def install_guard(db: Session) -> None:
    db.execute(text(GUARD_SQL))
    db.execute(text(GUARD_TRUNCATE_SQL))


def _canonical(e: AuditLog) -> str:
    return json.dumps({"ts": e.ts.isoformat(), "actor_id": e.actor_id, "actor_username": e.actor_username,
                       "actor_role": e.actor_role, "action": e.action, "resource_type": e.resource_type,
                       "resource_id": e.resource_id, "outcome": e.outcome, "ip": e.ip, "details": e.details},
                      sort_keys=True, default=str)


def audit(db: Session, user: User | None, action: str, resource_type: str | None = None,
          resource_id: str | None = None, outcome: str = "success", request: Request | None = None,
          details: dict | None = None, username: str | None = None) -> AuditLog:
    from app.auth.security import now
    db.execute(text("SELECT pg_advisory_xact_lock(727274)"))   # serialise chain appends
    prev = db.scalar(select(AuditLog.entry_hash).order_by(AuditLog.id.desc()).limit(1)) or GENESIS
    e = AuditLog(ts=now(), actor_id=user.id if user else None,
                 actor_username=user.username if user else username, actor_role=user.role if user else None,
                 action=action, resource_type=resource_type, resource_id=resource_id, outcome=outcome,
                 ip=request.client.host if request and request.client else None, details=details or {},
                 prev_hash=prev, entry_hash="")
    e.entry_hash = hashlib.sha256((prev + _canonical(e)).encode()).hexdigest()
    db.add(e)
    db.flush()
    return e


def verify_chain(db: Session) -> dict:
    prev, n = GENESIS, 0
    for e in db.scalars(select(AuditLog).order_by(AuditLog.id)):
        if e.prev_hash != prev or hashlib.sha256((prev + _canonical(e)).encode()).hexdigest() != e.entry_hash:
            return {"ok": False, "broken_at": e.id, "checked": n}
        prev, n = e.entry_hash, n + 1
    return {"ok": True, "checked": n}
