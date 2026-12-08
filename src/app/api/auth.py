"""Sign-in, sign-out, current user, and audited re-identification."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.auth.audit import audit
from app.auth.security import PERMISSIONS, authenticate, create_session, current_user, require, revoke_session
from app.db import get_db
from app.models import User
from app.privacy.reid import STAFF_TYPES, reidentify
from app.privacy.vault import Vault

router = APIRouter(prefix="/api", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=3, max_length=40, pattern=r"^[A-Za-z0-9._-]+$")
    password: str = Field(min_length=1, max_length=200)


@router.post("/auth/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)) -> dict:
    from app.config import get_settings
    from app.infra.kv import allow
    ip = request.client.host if request.client else "unknown"
    if not allow(f"login:{ip}", get_settings().rate_login_per_ip_per_min, 60):
        audit(db, None, "auth.login", "user", None, "denied", request, {"reason": "rate_limited"}, username=body.username)
        db.commit()
        raise HTTPException(429, "Too many sign-in attempts - wait a minute", headers={"Retry-After": "60"})
    user, reason = authenticate(db, body.username, body.password)
    if user is None:
        audit(db, None, "auth.login", "user", None, "failure", request, {"reason": reason}, username=body.username)
        db.commit()
        msg = "Account temporarily locked - try again later" if reason == "locked" else "Invalid username or password"
        raise HTTPException(401, msg)
    token = create_session(db, user)
    audit(db, user, "auth.login", "user", str(user.id), "success", request)
    db.commit()
    from app.api.tickets import pending_for
    return {"token": token, "token_type": "bearer", "user": _me(user), "notifications": pending_for(db, user)}


@router.post("/auth/logout")
def logout(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    revoke_session(db, request.state.token)
    audit(db, user, "auth.logout", "user", str(user.id), "success", request)
    db.commit()
    return {"ok": True}


def _me(user: User) -> dict:
    return {"id": user.id, "username": user.username, "display_name": user.display_name, "role": user.role,
            "permissions": sorted(PERMISSIONS.get(user.role, set()))}


@router.get("/auth/me")
def me(user: User = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    from app.api.tickets import pending_for
    return {**_me(user), "notifications": pending_for(db, user)}


class ReidIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    purpose: str = Field(min_length=3, max_length=60, pattern=r"^[a-z_:.0-9-]+$")  # e.g. ticket_review:42


@router.post("/reidentify")
def reidentify_text(body: ReidIn, request: Request, user: User = Depends(require("reidentify")),
                    db: Session = Depends(get_db)) -> dict:
    """Staff-only: turn vault tokens back into real values for display. Identity numbers are
    never revealed. Logged with the purpose and the tokens revealed (not the values)."""
    text_out, revealed = reidentify(db, Vault(), body.text, STAFF_TYPES)
    audit(db, user, "privacy.reidentify", "text", body.purpose, "success", request,
          {"tokens_revealed": len(revealed), "token_types": sorted({t.split("_")[0][1:] for t in revealed})})
    db.commit()
    return {"text": text_out, "revealed": len(revealed)}
