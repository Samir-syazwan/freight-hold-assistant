"""Staff authentication and server-side role-based authority.

- Passwords: scrypt (stdlib) with per-user salt; constant-time comparison.
- Sessions: random opaque bearer token; only its SHA-256 is stored; expiry + logout revocation.
- Lockout: 5 failed logins -> account locked for 15 minutes.
- Authority: every endpoint declares a permission; the role->permission map below is the
  single source of truth, checked on the server (hiding a button is never the control).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import StaffSession, User

ROLES = ("ops_exec", "supervisor", "admin")
SESSION_HOURS = 8
MAX_FAILED, LOCK_MINUTES = 5, 15
MIN_PASSWORD = 10

# Role -> permissions. Admin manages users, chat links and procedures but cannot approve
# replies or read shipment evidence (data minimisation, README 4.4).
PERMISSIONS: dict[str, set[str]] = {
    "ops_exec": {"shipments:read", "kb:search", "files:procedures", "files:cases", "reidentify",
                 "tickets:read_assigned", "tickets:approve", "tickets:edit", "tickets:reject", "tickets:reply",
                 "chatbot:use"},
    "supervisor": {"shipments:read", "kb:search", "files:procedures", "files:cases", "reidentify",
                   "tickets:read_assigned", "tickets:read_all", "tickets:approve", "tickets:edit", "tickets:reject",
                   "tickets:reply", "tickets:reassign", "tickets:overdue", "audit:read_approvals", "chatbot:use"},
    "admin": {"kb:search", "files:procedures", "users:manage", "telegram:link", "procedures:manage",
              "audit:read_all", "reidentify", "chatbot:use"},
}


def now() -> datetime:
    return datetime.now(timezone.utc)


# --- passwords -------------------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, dk_b64 = stored.split("$")
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


def check_password_policy(password: str) -> None:
    if len(password) < MIN_PASSWORD or password.isalpha() or password.isdigit():
        raise HTTPException(422, f"Password must be at least {MIN_PASSWORD} characters and mix letters and digits")


# --- sessions --------------------------------------------------------------------------
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Session, user: User) -> str:
    token = secrets.token_urlsafe(32)
    db.add(StaffSession(token_hash=_token_hash(token), user_id=user.id, created_at=now(),
                        expires_at=now() + timedelta(hours=SESSION_HOURS)))
    return token


def revoke_session(db: Session, token: str) -> None:
    s = db.get(StaffSession, _token_hash(token))
    if s:
        s.revoked = True


bearer = HTTPBearer(auto_error=False)


def current_user(request: Request, creds: HTTPAuthorizationCredentials | None = Depends(bearer),
                 db: Session = Depends(get_db)) -> User:
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(401, "Not signed in", headers={"WWW-Authenticate": "Bearer"})
    s = db.get(StaffSession, _token_hash(creds.credentials))
    if s is None or s.revoked or s.expires_at < now():
        raise HTTPException(401, "Session expired or invalid", headers={"WWW-Authenticate": "Bearer"})
    user = db.get(User, s.user_id)
    if user is None or not user.is_active:
        raise HTTPException(401, "Account disabled")
    from app.config import get_settings
    from app.infra.kv import allow
    if not allow(f"api:{user.id}", get_settings().rate_api_per_user_per_min, 60):
        raise HTTPException(429, "Too many requests - slow down", headers={"Retry-After": "60"})
    request.state.user = user
    request.state.token = creds.credentials
    return user


def has(user: User, perm: str) -> bool:
    return perm in PERMISSIONS.get(user.role, set())


def require(perm: str):
    """FastAPI dependency: the signed-in user must hold `perm`; denials are audited."""
    def dep(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)) -> User:
        if not has(user, perm):
            from app.auth.audit import audit
            audit(db, user, "access.denied", "endpoint", request.url.path, "denied", request, {"permission": perm})
            db.commit()
            raise HTTPException(403, "Your role is not allowed to do this")
        return user
    return dep


def authenticate(db: Session, username: str, password: str) -> tuple[User | None, str]:
    """Returns (user, reason). Applies lockout; never says whether the username exists."""
    user = db.scalar(select(User).where(User.username == username))
    if user is None:
        verify_password(password, hash_password("dummy-password-1"))  # equalise timing
        return None, "invalid"
    if not user.is_active:
        return None, "disabled"
    if user.locked_until and user.locked_until > now():
        return None, "locked"
    if not verify_password(password, user.password_hash):
        user.failed_logins += 1
        if user.failed_logins >= MAX_FAILED:
            user.locked_until = now() + timedelta(minutes=LOCK_MINUTES)
            user.failed_logins = 0
        return None, "invalid"
    user.failed_logins = 0
    user.locked_until = None
    return user, "ok"
