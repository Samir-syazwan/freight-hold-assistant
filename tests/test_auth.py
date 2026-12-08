"""Phase 7: sign-in, server-side role authority, signed links, lockout, audit log."""
import secrets

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from app.auth.security import hash_password, now, verify_password
from app.db import SessionLocal
from app.main import app
from app.models import AuditLog, StaffSession, User

client = TestClient(app)
PW = "Test" + secrets.token_hex(6) + "9"
TAG = secrets.token_hex(3)
ROLES = {"ops": "ops_exec", "sup": "supervisor", "adm": "admin"}


@pytest.fixture(scope="module")
def tokens():
    names = {k: f"t_{k}_{TAG}" for k in ROLES}
    with SessionLocal.begin() as db:
        for k, role in ROLES.items():
            db.add(User(username=names[k], display_name=f"Test {k}", role=role, password_hash=hash_password(PW),
                        created_at=now()))
    toks = {}
    for k in ROLES:
        r = client.post("/api/auth/login", json={"username": names[k], "password": PW})
        assert r.status_code == 200, r.text
        toks[k] = r.json()["token"]
    yield toks
    with SessionLocal.begin() as db:
        ids = list(db.scalars(select(User.id).where(User.username.like(f"t_%_{TAG}"))))
        db.execute(delete(StaffSession).where(StaffSession.user_id.in_(ids)))
        db.execute(delete(User).where(User.id.in_(ids)))


def h(tok):
    return {"Authorization": f"Bearer {tok}"}


def test_password_hashing():
    hp = hash_password("Abcdefgh12")
    assert hp.startswith("scrypt$") and "Abcdefgh12" not in hp
    assert verify_password("Abcdefgh12", hp) and not verify_password("abcdefgh12", hp)


@pytest.mark.parametrize("url", ["/api/shipments/IM260001/analysis", "/api/kb/search?q=permit pending",
                                 "/api/admin/users", "/api/audit", "/files/procedures/SOP-IMP-04_v3_import_permit.pdf"])
def test_unauthenticated_is_rejected(url):
    assert client.get(url).status_code == 401


def test_role_matrix(tokens):
    expect = {  # url: {role: status}
        "/api/shipments/IM260001/analysis": {"ops": 200, "sup": 200, "adm": 403},
        "/api/admin/users": {"ops": 403, "sup": 403, "adm": 200},
        "/api/admin/procedures": {"ops": 403, "sup": 403, "adm": 200},
        "/api/audit": {"ops": 403, "sup": 200, "adm": 200},
        "/files/closed_cases/CC-2025-001.pdf": {"ops": 200, "sup": 200, "adm": 403},
        "/files/procedures/SOP-IMP-04_v3_import_permit.pdf": {"ops": 200, "sup": 200, "adm": 200},
    }
    for url, by_role in expect.items():
        for role, status in by_role.items():
            assert client.get(url, headers=h(tokens[role])).status_code == status, (url, role)


def test_admin_cannot_create_users_as_ops_direct_request(tokens):
    body = {"username": f"t_x_{TAG}", "display_name": "X", "role": "admin", "password": "Abcdefgh1234"}
    assert client.post("/api/admin/users", json=body, headers=h(tokens["ops"])).status_code == 403
    with SessionLocal() as db:   # the denial itself is audited
        e = db.scalar(select(AuditLog).where(AuditLog.action == "access.denied").order_by(AuditLog.id.desc()))
        assert e.details.get("permission") == "users:manage"


def test_signed_links(tokens):
    r = client.get("/api/kb/search", params={"q": "import permit pending who pays"}, headers=h(tokens["ops"]))
    link = r.json()["procedures"][0]["link"]
    from urllib.parse import urlsplit
    u = urlsplit(link)
    path_q = f"{u.path}?{u.query}"
    assert client.get(path_q).status_code == 200                       # works without a bearer token
    assert client.get(path_q.replace("sig=", "sig=0")).status_code == 401  # tampered
    import re
    expired = re.sub(r"exp=\d+", "exp=1", path_q)
    assert client.get(expired).status_code == 401


def test_admin_search_hides_closed_cases(tokens):
    r = client.get("/api/kb/search", params={"q": "customs examination who pays"}, headers=h(tokens["adm"]))
    assert r.status_code == 200 and r.json()["cases"] == []


def test_lockout_after_five_failures():
    name = f"t_lock_{TAG}"
    with SessionLocal.begin() as db:
        db.add(User(username=name, display_name="Lock", role="ops_exec", password_hash=hash_password(PW), created_at=now()))
    for _ in range(5):
        assert client.post("/api/auth/login", json={"username": name, "password": "wrongpass1"}).status_code == 401
    r = client.post("/api/auth/login", json={"username": name, "password": PW})
    assert r.status_code == 401 and "locked" in r.json()["detail"]
    with SessionLocal.begin() as db:
        db.execute(delete(User).where(User.username == name))


def test_logout_revokes_session():
    name = f"t_out_{TAG}"
    with SessionLocal.begin() as db:
        db.add(User(username=name, display_name="Out", role="ops_exec", password_hash=hash_password(PW), created_at=now()))
    tok = client.post("/api/auth/login", json={"username": name, "password": PW}).json()["token"]
    assert client.get("/api/auth/me", headers=h(tok)).status_code == 200
    client.post("/api/auth/logout", headers=h(tok))
    assert client.get("/api/auth/me", headers=h(tok)).status_code == 401
    with SessionLocal.begin() as db:
        uid = db.scalar(select(User.id).where(User.username == name))
        db.execute(delete(StaffSession).where(StaffSession.user_id == uid))
        db.execute(delete(User).where(User.id == uid))


def test_reidentify_never_reveals_ids(tokens):
    from app.privacy.vault import Vault
    v = Vault()
    p, i = v.token_for("Test Person Zed", "PERSON"), v.token_for("900101-14-5678", "ID")
    with SessionLocal.begin() as db:
        v.flush(db)
    r = client.post("/api/reidentify", json={"text": f"{p} {i}", "purpose": "test:1"}, headers=h(tokens["ops"]))
    assert r.json()["text"] == f"Test Person Zed {i}"


def test_audit_log_is_append_only_and_chained(tokens):
    r = client.get("/api/audit", headers=h(tokens["adm"]))
    assert r.json()["chain"]["ok"]
    with SessionLocal() as db:
        with pytest.raises(Exception):
            db.execute(text("UPDATE audit_log SET outcome='success' WHERE id=(SELECT min(id) FROM audit_log)"))
            db.commit()
        db.rollback()
        with pytest.raises(Exception):
            db.execute(text("DELETE FROM audit_log"))
            db.commit()
        db.rollback()


def test_supervisor_sees_only_approval_history(tokens):
    entries = client.get("/api/audit", headers=h(tokens["sup"])).json()["entries"]
    assert all(e["action"].startswith(("ticket.", "privacy.")) for e in entries)


def test_upload_rejects_non_pdf(tokens, monkeypatch):
    files = {"file": ("evil.pdf", b"MZ\x90\x00 not a pdf", "application/pdf")}
    data = {"doc_code": "TST-01", "version": "1", "title": "Test", "effective_date": "2026-11-20"}
    r = client.post("/api/admin/procedures", data=data, files=files, headers=h(tokens["adm"]))
    assert r.status_code == 415
    assert client.post("/api/admin/procedures", data=data, files=files, headers=h(tokens["ops"])).status_code == 403


def test_upload_new_version_supersedes_previous(tokens, monkeypatch):
    import pathlib
    import pymupdf
    import app.rag.index as idx
    from app.models import ProcedureDoc
    monkeypatch.setattr(idx, "build", lambda: None)   # no reindex during the test
    doc = pymupdf.open(); doc.new_page().insert_text((72, 72), "1. Purpose\n1.1 Test procedure."); pdf = doc.tobytes()
    data = {"doc_code": "TST-99", "title": "Test procedure", "effective_date": "2026-11-20"}
    try:
        for v in ("1", "2"):
            r = client.post("/api/admin/procedures", data={**data, "version": v},
                            files={"file": ("../../evil name.pdf", pdf, "application/pdf")}, headers=h(tokens["adm"]))
            assert r.status_code == 201, r.text
            assert r.json()["file"] == f"TST-99_v{v}_test_procedure.pdf"   # server-chosen name
        with SessionLocal() as db:
            rows = {p.version: p.status for p in db.scalars(select(ProcedureDoc).where(ProcedureDoc.doc_code == "TST-99"))}
            assert rows == {"1": "Superseded", "2": "Current"}
            assert db.scalar(select(AuditLog).where(AuditLog.action == "procedure.upload").order_by(AuditLog.id.desc())).resource_id == "TST-99 v2"
        dup = client.post("/api/admin/procedures", data={**data, "version": "2"},
                          files={"file": ("x.pdf", pdf, "application/pdf")}, headers=h(tokens["adm"]))
        assert dup.status_code == 409
    finally:
        with SessionLocal.begin() as db:
            for p in db.scalars(select(ProcedureDoc).where(ProcedureDoc.doc_code == "TST-99")):
                pathlib.Path(p.path).unlink(missing_ok=True)
                db.delete(p)
