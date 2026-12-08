"""Shared fixtures: temporary signed-in staff accounts (removed after the session)."""
import os
import secrets

# Tests sign in many throwaway users quickly; real limits are tested explicitly in test_load.py.
os.environ.setdefault("RATE_LOGIN_PER_IP_PER_MIN", "100000")
os.environ.setdefault("RATE_API_PER_USER_PER_MIN", "100000")
os.environ.setdefault("RATE_DRAFTS_PER_CHAT_PER_10MIN", "100000")

import pytest


@pytest.fixture(scope="session")
def staff_headers():
    from fastapi.testclient import TestClient
    from sqlalchemy import delete, select

    from app.auth.security import hash_password, now
    from app.db import SessionLocal
    from app.main import app
    from app.models import StaffSession, User

    tag, pw = secrets.token_hex(3), "Fx" + secrets.token_hex(6) + "7"
    client, made = TestClient(app), {}

    def get(role: str = "ops_exec") -> dict:
        if role not in made:
            name = f"t_{role}_{tag}"
            with SessionLocal.begin() as db:
                db.add(User(username=name, display_name=f"Test {role}", role=role,
                            password_hash=hash_password(pw), created_at=now()))
            tok = client.post("/api/auth/login", json={"username": name, "password": pw}).json()["token"]
            made[role] = {"Authorization": f"Bearer {tok}"}
        return made[role]

    yield get
    with SessionLocal.begin() as db:
        ids = list(db.scalars(select(User.id).where(User.username.like(f"t_%_{tag}"))))
        db.execute(delete(StaffSession).where(StaffSession.user_id.in_(ids)))
        db.execute(delete(User).where(User.id.in_(ids)))
