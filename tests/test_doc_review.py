"""Document review queue: role checks, ID cards withheld, input validation (no real data is changed)."""
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models as M
from app.db import SessionLocal
from app.main import app
from app.privacy.masker import EMAIL_RE, NRIC_RE, PHONE_RE

client = TestClient(app)


def test_review_queue_roles_and_privacy(staff_headers):
    assert client.get("/api/documents/review", headers=staff_headers("admin")).status_code == 403
    assert client.get("/api/documents/review").status_code == 401
    r = client.get("/api/documents/review", headers=staff_headers("ops_exec"))
    assert r.status_code == 200
    q = r.json()
    with SessionLocal() as db:
        n_unlinked = len(list(db.scalars(select(M.Document.id).where(M.Document.job_no.is_(None)))))
    assert len(q["unlinked"]) == n_unlinked
    for d in q["unlinked"]:
        if d["sensitive"]:
            assert d["masked_text"] == ""                        # ID-card text never leaves the server
        assert not (EMAIL_RE.search(d["masked_text"]) or PHONE_RE.search(d["masked_text"]) or NRIC_RE.search(d["masked_text"]))
    assert all(m.keys() >= {"job_no", "value_a", "value_b"} for m in q["uncertain"])


def test_review_actions_validate_input(staff_headers):
    h = staff_headers("ops_exec")
    with SessionLocal() as db:
        doc = db.scalar(select(M.Document.id).where(M.Document.job_no.is_(None)).limit(1))
        decided = db.scalar(select(M.DocumentMismatch.id).where(M.DocumentMismatch.verdict == "mismatch").limit(1))
    assert client.post("/api/documents/999999999/link", json={"job_no": "IM260001"}, headers=h).status_code == 404
    assert client.post(f"/api/documents/{doc}/link", json={"job_no": "IM; DROP"}, headers=h).status_code == 422
    assert client.post(f"/api/documents/{doc}/link", json={"job_no": "IM999999"}, headers=h).status_code == 404
    assert client.post(f"/api/documents/mismatches/{decided}/decide", json={"decision": "confirm"}, headers=h).status_code == 409
    assert client.post(f"/api/documents/mismatches/{decided}/decide", json={"decision": "maybe"}, headers=h).status_code == 422
    assert client.post(f"/api/documents/{doc}/link", json={"job_no": "IM260001"},
                       headers=staff_headers("admin")).status_code == 403
