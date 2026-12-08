"""Phase 11: rate limits, Redis fallback, concurrency slot, circuit breaker, degraded search,
parallel workers without duplicates."""
import threading
import uuid

import pytest
from sqlalchemy import delete, func, select

from app import models as M
from app.auth.security import now
from app.config import get_settings
from app.db import SessionLocal
from app.infra import kv


def test_fixed_window_limit():
    key = f"t:{uuid.uuid4()}"
    assert [kv.allow(key, 3, 60) for _ in range(5)] == [True, True, True, False, False]


def test_memory_fallback_when_redis_down(monkeypatch):
    monkeypatch.setattr(kv, "client", lambda: None)
    key = f"t:{uuid.uuid4()}"
    assert [kv.allow(key, 2, 60) for _ in range(3)] == [True, True, False]
    kv.cache_set(f"x:{key}", {"a": 1})
    assert kv.cache_get(f"x:{key}") == {"a": 1}


def test_slot_capacity():
    name = f"t{uuid.uuid4().hex[:6]}"
    with kv.slot(name, 1, wait_s=0.5):
        with pytest.raises(TimeoutError):
            with kv.slot(name, 1, wait_s=0.5):
                pass
    with kv.slot(name, 1, wait_s=0.5):   # released again
        pass


def test_breaker_opens_and_fails_fast(monkeypatch):
    import httpx
    from app.agent import llm
    calls = []

    def boom(*a, **k):
        calls.append(1)
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(llm.httpx, "post", boom)
    kv.breaker_reset("llm")
    try:
        for _ in range(get_settings().breaker_failures):
            with pytest.raises(llm.LLMError):
                llm.chat_json("draft_reply_v2", "FACTS: none", llm.SCHEMA)
        assert kv.breaker_open("llm")
        n = len(calls)
        with pytest.raises(llm.LLMError, match="circuit open"):
            llm.chat_json("draft_reply_v2", "FACTS: none", llm.SCHEMA)
        assert len(calls) == n          # no model call while open
        with SessionLocal() as db:
            assert db.scalar(select(M.AiTrace).order_by(M.AiTrace.id.desc())).outcome == "circuit_open"
    finally:
        kv.breaker_reset("llm")


def test_kb_search_degrades_to_keywords(monkeypatch):
    from app.rag import search
    from app.rag.embed import EmbeddingError
    monkeypatch.setattr(search, "semantic_search", lambda *a, **k: (_ for _ in ()).throw(EmbeddingError("down")))
    with SessionLocal() as db:
        from app.privacy.dictionary import build_masker
        m = build_masker(db)
    r = search.search_kb(f"customs physical examination charges consignee {uuid.uuid4().hex[:4]}", m)
    assert r.get("degraded") and "bm25" in r["method"]
    assert all(p["status"] == "Current" for p in r["procedures"])


def test_login_rate_limit(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    monkeypatch.setattr(get_settings(), "rate_login_per_ip_per_min", 3)
    c = TestClient(app, client=(f"10.9.{uuid.uuid4().int % 250}.{uuid.uuid4().int % 250}", 5000))
    codes = [c.post("/api/auth/login", json={"username": "nobody", "password": "wrongpass1"}).status_code for _ in range(5)]
    assert codes[:3] == [401, 401, 401] and codes[3:] == [429, 429]


def test_parallel_workers_never_process_a_ticket_twice(monkeypatch):
    from app.agent import pipeline
    from app.agent.llm import LLMError
    from app.privacy.dictionary import build_masker
    monkeypatch.setattr(pipeline, "draft", lambda *a, **k: (_ for _ in ()).throw(LLMError("offline")))
    chat, base = 990000777, -900000 - uuid.uuid4().int % 100000
    with SessionLocal.begin() as db:
        for i in range(12):
            db.add(M.Ticket(update_id=base - i, chat_id=chat, linked=False, status="New", text_raw="Where is IM260001?",
                            text_masked="Where is IM260001?", created_at=now(), updated_at=now()))
    with SessionLocal() as db:
        masker = build_masker(db)

    def worker():
        with SessionLocal() as db:
            pipeline.process_new(db, masker, limit=50)
    threads = [threading.Thread(target=worker) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    try:
        with SessionLocal() as db:
            ids = list(db.scalars(select(M.Ticket.id).where(M.Ticket.chat_id == chat)))
            per = dict(db.execute(select(M.TicketEvent.ticket_id, func.count()).where(
                M.TicketEvent.ticket_id.in_(ids), M.TicketEvent.event.in_(["drafted", "manual"]))
                .group_by(M.TicketEvent.ticket_id)).all())
            assert len(ids) == 12 and all(per.get(i) == 1 for i in ids)
            assert db.scalar(select(func.count()).select_from(M.Ticket).where(M.Ticket.chat_id == chat, M.Ticket.status == "New")) == 0
    finally:
        with SessionLocal.begin() as db:
            db.execute(delete(M.Ticket).where(M.Ticket.chat_id == chat))
