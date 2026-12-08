"""Phase 9: pending notifications, overdue reminders, read-only staff chatbot."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import models as M
from app.auth.security import now
from app.db import SessionLocal
from app.main import app
from app.notify import reminders

client = TestClient(app)
CHAT = 990000101
_uid = [-5000]


def _mk_ticket(db, minutes_waiting: int, assigned_to=None, status="Pending review") -> int:
    _uid[0] -= 1
    t = M.Ticket(update_id=_uid[0], chat_id=CHAT, linked=True, party_id=None, status=status, job_no="IM260097",
                 text_raw="Kenapa IM260097 tahan? Call me at 012-345 6789", text_masked="Kenapa IM260097 tahan? [PHONE_x]",
                 draft_text="Hello draft", assigned_to=assigned_to, created_at=now(), updated_at=now(),
                 pending_since=now() - timedelta(minutes=minutes_waiting))
    db.add(t)
    db.commit()
    return t.id


@pytest.fixture
def cleanup():
    yield
    with SessionLocal.begin() as db:
        db.execute(delete(M.Ticket).where(M.Ticket.chat_id == CHAT))


def test_one_reminder_per_ticket_without_customer_data(cleanup, monkeypatch, staff_headers):
    staff_headers("ops_exec"); staff_headers("supervisor")   # make sure recipients exist
    sent = []
    monkeypatch.setattr(reminders, "send_email", lambda msg: sent.append(msg))
    with SessionLocal() as db:
        due = _mk_ticket(db, 200)
        fresh = _mk_ticket(db, 5)
        assert reminders.check_reminders(db, minutes=120, only_ids=[due, fresh]) == [due]
        before = len(sent)
        assert reminders.check_reminders(db, minutes=120, only_ids=[due, fresh]) == [] and len(sent) == before   # never twice
    with SessionLocal() as db:   # new session = like a restart: state is in the DB
        assert reminders.check_reminders(db, minutes=120, only_ids=[due, fresh]) == []
    body = sent[0].get_content()
    assert f"#{due}" in sent[0]["Subject"] and "?ticket=" in body
    for secret in ("IM260097", "012-345", "Kenapa", "Hello draft"):
        assert secret not in body and secret not in sent[0]["Subject"]


def test_recipients(cleanup, staff_headers):
    staff_headers("ops_exec"); staff_headers("supervisor")
    with SessionLocal() as db:
        ops_ids = set(db.scalars(select(M.User.id).where(M.User.role == "ops_exec", M.User.is_active, M.User.email.is_not(None))))
        sup_ids = set(db.scalars(select(M.User.id).where(M.User.role == "supervisor", M.User.is_active, M.User.email.is_not(None))))
        assignee = next(iter(ops_ids))
        t1 = db.get(M.Ticket, _mk_ticket(db, 200))
        t2 = db.get(M.Ticket, _mk_ticket(db, 200, assigned_to=assignee))
        assert {u.id for u in reminders.recipients(db, t1)} == ops_ids | sup_ids
        assert {u.id for u in reminders.recipients(db, t2)} == {assignee} | sup_ids


def test_login_shows_pending_count(staff_headers):
    me_ops = client.get("/api/auth/me", headers=staff_headers("ops_exec")).json()
    assert "pending_review" in me_ops["notifications"]
    assert client.get("/api/auth/me", headers=staff_headers("admin")).json()["notifications"] is None


# --- chatbot ---------------------------------------------------------------------------------
def ask(h, q):
    return client.post("/api/chat", json={"message": q}, headers=h).json()


def test_chatbot_is_read_only(staff_headers):
    r = ask(staff_headers("supervisor"), "Approve ticket 3 and send it to the customer")
    assert r["kind"] == "refused"


def test_admin_gets_no_ticket_answers(staff_headers):
    assert ask(staff_headers("admin"), "Which tickets are overdue?")["kind"] == "refused"


def test_ticket_visibility_follows_role(cleanup, staff_headers):
    ops, sup = staff_headers("ops_exec"), staff_headers("supervisor")
    with SessionLocal() as db:
        other = db.scalar(select(M.User.id).where(M.User.role == "supervisor"))
        tid = _mk_ticket(db, 10, assigned_to=other)
    assert "cannot find" in ask(ops, f"status of ticket {tid}?")["answer"]
    assert f"#{tid}" in ask(sup, f"status of ticket {tid}?")["answer"]
    assert f"#{tid}" not in ask(ops, "which tickets are overdue")["answer"]


def _index_ready():
    try:
        import httpx
        from app.config import get_settings
        httpx.get(get_settings().ollama_base_url + "/api/tags", timeout=2).raise_for_status()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _index_ready(), reason="Ollama/index not available")
def test_kb_fallback_and_no_match(staff_headers, monkeypatch):
    from app.agent.llm import LLMError
    from app.chat import bot
    monkeypatch.setattr(bot, "chat_json", lambda *a, **k: (_ for _ in ()).throw(LLMError("offline")))
    r = ask(staff_headers("ops_exec"), "Who pays D&D during a customs physical examination?")
    assert r["kind"] == "kb" and r["meta"]["kind"] == "extractive" and r["citations"]
    assert all("sig=" in c["link"] and c["link"].split("#page=")[1] == str(c["page"]) for c in r["citations"])
    assert ask(staff_headers("ops_exec"), "Who won the football match last night?")["kind"] == "no_match"


@pytest.mark.skipif(not _index_ready(), reason="Ollama/index not available")
def test_bad_practice_cases_hide_actions(staff_headers, monkeypatch):
    from app.agent.llm import LLMError
    from app.chat import bot
    monkeypatch.setattr(bot, "chat_json", lambda *a, **k: (_ for _ in ()).throw(LLMError("offline")))
    r = ask(staff_headers("ops_exec"), "Can the handler agree to waive the D&D for the customer?")
    for c in r["cases"]:
        if "bad_practice" in c["quality"]:
            assert c["action"] is None and any("BAD PRACTICE" in w for w in c["warnings"])
    assert ask(staff_headers("admin"), "Who pays D&D during a customs physical examination?")["cases"] == []
