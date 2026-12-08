"""Load and resilience test (README 6 'load management', grading F).

Usage: PYTHONPATH=src python -m app.ops.loadtest [--messages 120] [--workers 3] [--staff 20] [--requests 600]
Needs: API on STAFF_API_URL (8010), Telegram simulator (8082), Postgres, Redis.

1. Customer burst: N messages (linked chats about their own shipments, other customers'
   shipments, no reference, and an unlinked chat) sent concurrently to the simulator;
   W worker processes run in parallel with an unreachable model (LLM_MODEL=does-not-exist)
   to show degradation. Checks: every message -> exactly one ticket, each processed once,
   per-chat rate limit applied, circuit breaker opened, template fallbacks used.
2. Staff load: S concurrent staff users, R API requests (analysis, KB search, tickets);
   p50/p95 latency, errors, 429s from the per-user limit; login brute force -> 429.
3. Redis outage: Redis stopped -> API still answers (in-process fallback).
All temporary users and load-test tickets are removed afterwards. Nothing is approved or sent.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import secrets
import statistics
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx
from sqlalchemy import delete, func, select

from app import models as M
from app.auth.security import hash_password, now
from app.config import PROJECT_ROOT, get_settings
from app.db import SessionLocal

API = os.environ.get("STAFF_API_URL", "http://127.0.0.1:8010")
SIM = get_settings().telegram_api_base
UNLINKED_CHAT = 799999901


def _messages(n: int) -> list[tuple[int, str]]:
    with SessionLocal() as db:
        links = list(db.scalars(select(M.TelegramLink).where(M.TelegramLink.active.is_(True))))
        jobs_by_party = {}
        for j in db.scalars(select(M.Job)):
            jobs_by_party.setdefault(j.party_id, []).append(j.job_no)
        all_jobs = [j for js in jobs_by_party.values() for j in js]
    rnd = random.Random(7)
    out = []
    for i in range(n):
        kind = rnd.random()
        if kind < 0.08:
            out.append((UNLINKED_CHAT, f"Why is {rnd.choice(all_jobs)} held? [load {i}]"))
            continue
        link = rnd.choice(links)
        own = jobs_by_party.get(link.party_id) or all_jobs
        if kind < 0.70:
            out.append((link.chat_id, rnd.choice(["Why is {} still held?", "Kenapa {} masih tahan?",
                                                   "Caj demurrage untuk {} kenapa tinggi?", "Any update on {}?"]).format(rnd.choice(own)) + f" [load {i}]"))
        elif kind < 0.85:
            out.append((link.chat_id, f"Status of {rnd.choice(all_jobs)} please [load {i}]"))
        else:
            out.append((link.chat_id, f"Where is my container? [load {i}]"))
    return out


def customer_burst(n: int, workers: int) -> dict:
    with SessionLocal() as db:
        start_id = db.scalar(select(func.coalesce(func.max(M.Ticket.id), 0)))
    msgs = _messages(n)
    t0 = time.time()
    with ThreadPoolExecutor(20) as ex:
        codes = list(ex.map(lambda m: httpx.post(f"{SIM}/send", data={"chat_id": m[0], "text": m[1]}, timeout=30).status_code, msgs))
    sent_s = time.time() - t0
    env = {**os.environ, "PYTHONPATH": "src", "LLM_MODEL": "does-not-exist", "LLM_TIMEOUT_S": "20"}
    procs = [subprocess.Popen([sys.executable, "-m", "app.telegram.worker"], cwd=PROJECT_ROOT, env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for _ in range(workers)]
    t1, deadline = time.time(), time.time() + 900
    try:
        while time.time() < deadline:
            time.sleep(3)
            with SessionLocal() as db:
                got = db.scalar(select(func.count()).select_from(M.Ticket).where(M.Ticket.id > start_id))
                waiting = db.scalar(select(func.count()).select_from(M.Ticket).where(M.Ticket.id > start_id, M.Ticket.status == "New"))
            if got >= n and waiting == 0:
                break
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait(timeout=30)
    drain_s = time.time() - t1
    with SessionLocal() as db:
        ts = list(db.scalars(select(M.Ticket).where(M.Ticket.id > start_id)))
        ids = [t.id for t in ts]
        processed_events = db.execute(select(M.TicketEvent.ticket_id, func.count()).where(
            M.TicketEvent.ticket_id.in_(ids), M.TicketEvent.event.in_(["drafted", "manual"])).group_by(M.TicketEvent.ticket_id)).all()
        traces = db.execute(select(M.AiTrace.outcome, func.count()).where(M.AiTrace.ts >= datetime.fromtimestamp(t1, timezone.utc))
                            .group_by(M.AiTrace.outcome)).all()
        sent_out = db.scalar(select(func.count()).select_from(M.Outbox).where(M.Outbox.ticket_id.in_(ids)))
    per = [c for _, c in processed_events]
    return {
        "messages_sent": n, "simulator_accepted": sum(200 <= c < 400 for c in codes),   # /send answers with a redirect "send_seconds": round(sent_s, 1),
        "workers": workers, "drain_seconds": round(drain_s, 1),
        "tickets_created": len(ts), "unique_update_ids": len({t.update_id for t in ts}),
        "still_new": sum(t.status == "New" for t in ts),
        "processed_exactly_once": sum(1 for c in per if c == 1), "processed_more_than_once": sum(1 for c in per if c > 1),
        "by_status": {s: sum(t.status == s for t in ts) for s in sorted({t.status for t in ts})},
        "drafts_by_kind": {k: sum((t.draft_meta or {}).get("kind", (t.draft_meta or {}).get("template")) == k for t in ts)
                           for k in sorted({(t.draft_meta or {}).get("kind", (t.draft_meta or {}).get("template")) for t in ts if t.draft_text})},
        "rate_limited_tickets": sum((t.manual_reason or "").startswith("Many messages") for t in ts),
        "model_trace_outcomes": dict(traces), "replies_sent_without_approval": sent_out,
        "_ticket_ids": ids,
    }


def _temp_users(k: int) -> tuple[list[dict], list[int]]:
    pw = "Lt" + secrets.token_hex(8) + "1"
    tag = secrets.token_hex(3)
    with SessionLocal.begin() as db:
        for i in range(k):
            db.add(M.User(username=f"load_{tag}_{i}", display_name=f"Load {i}", role="ops_exec",
                                 password_hash=hash_password(pw), created_at=now()))
    # Sessions are created server-side: logging 20 users in over HTTP from one address would
    # (correctly) trip the per-IP sign-in limit, which is tested separately below.
    from app.auth.security import create_session
    heads, ids = [], []
    with SessionLocal.begin() as db:
        for u in db.scalars(select(M.User).where(M.User.username.like(f"load_{tag}_%"))):
            heads.append({"Authorization": f"Bearer {create_session(db, u)}"})
            ids.append(u.id)
    return heads, ids


def staff_load(staff: int, requests: int) -> dict:
    heads, uids = _temp_users(staff)
    with SessionLocal() as db:
        jobs = list(db.scalars(select(M.Job.job_no)))
    qs = ["who pays during customs examination", "import permit pending what to do", "K2 query response time",
          "free time Orchid import", "document mismatch consignee name"]
    rnd = random.Random(3)
    calls = []
    for i in range(requests):
        h = heads[i % staff]
        kind = rnd.choice(["analysis", "analysis", "kb", "tickets"])
        calls.append((kind, h, rnd.choice(jobs) if kind == "analysis" else rnd.choice(qs)))

    def do(c):
        kind, h, arg = c
        url = {"analysis": f"/api/shipments/{arg}/analysis", "kb": "/api/kb/search", "tickets": "/api/tickets"}[kind]
        t = time.time()
        try:
            r = httpx.get(API + url, headers=h, params={"q": arg} if kind == "kb" else None, timeout=60)
            return kind, r.status_code, time.time() - t
        except httpx.HTTPError:
            return kind, 0, time.time() - t
    t0 = time.time()
    with ThreadPoolExecutor(staff) as ex:
        res = list(ex.map(do, calls))
    wall = time.time() - t0
    ok = [d for _, s, d in res if s == 200]
    # one user hammering past the per-user limit
    burst = [httpx.get(API + "/api/tickets", headers=heads[0], timeout=30).status_code for _ in range(get_settings().rate_api_per_user_per_min + 10)]
    # login brute force from one address
    brute = [httpx.post(f"{API}/api/auth/login", json={"username": "nobody", "password": "wrongpass1"}, timeout=30).status_code
             for _ in range(get_settings().rate_login_per_ip_per_min + 5)]
    with SessionLocal.begin() as db:
        db.execute(delete(M.StaffSession).where(M.StaffSession.user_id.in_(uids)))
        db.execute(delete(M.User).where(M.User.id.in_(uids)))
    pct = lambda xs, p: round(sorted(xs)[min(len(xs) - 1, int(len(xs) * p))] * 1000) if xs else None
    by_kind = {}
    for kind, s, d in res:
        b = by_kind.setdefault(kind, {"n": 0, "ok": 0, "lat": []})
        b["n"] += 1
        if s == 200:
            b["ok"] += 1
            b["lat"].append(d)
    return {
        "staff_users": staff, "requests": requests, "wall_seconds": round(wall, 1), "throughput_rps": round(requests / wall, 1),
        "status_counts": {str(s): sum(1 for _, x, _ in res if x == s) for s in sorted({x for _, x, _ in res})},
        "latency_ms": {"p50": pct(ok, 0.5), "p95": pct(ok, 0.95), "max": pct(ok, 0.999)},
        "by_endpoint": {k: {"n": v["n"], "ok": v["ok"], "p50_ms": pct(v["lat"], 0.5), "p95_ms": pct(v["lat"], 0.95)} for k, v in by_kind.items()},
        "single_user_burst": {"requests": len(burst), "429": burst.count(429)},
        "login_brute_force": {"attempts": len(brute), "401": brute.count(401), "429": brute.count(429)},
    }


def redis_outage() -> dict:
    heads, uids = _temp_users(1)
    compose = ["docker", "compose", "-f", str(PROJECT_ROOT / "docker-compose.app.yml")]
    subprocess.run(compose + ["stop", "redis"], capture_output=True)
    try:
        time.sleep(1)
        t = time.time()
        codes = [httpx.get(f"{API}/api/shipments/IM260001/analysis", headers=heads[0], timeout=60).status_code for _ in range(5)]
        kb = httpx.get(f"{API}/api/kb/search", headers=heads[0], params={"q": "customs examination who pays"}, timeout=60)
        dt = time.time() - t
    finally:
        subprocess.run(compose + ["start", "redis"], capture_output=True)
    with SessionLocal.begin() as db:
        db.execute(delete(M.StaffSession).where(M.StaffSession.user_id.in_(uids)))
        db.execute(delete(M.User).where(M.User.id.in_(uids)))
    return {"analysis_status_codes": codes, "kb_search_status": kb.status_code,
            "kb_found_procedures": len(kb.json().get("procedures", [])) if kb.status_code == 200 else None,
            "seconds_for_6_requests": round(dt, 1)}


def cleanup(ticket_ids: list[int]) -> None:
    with SessionLocal.begin() as db:
        db.execute(delete(M.TicketReminder).where(M.TicketReminder.ticket_id.in_(ticket_ids)))
        db.execute(delete(M.Outbox).where(M.Outbox.ticket_id.in_(ticket_ids)))
        db.execute(delete(M.Ticket).where(M.Ticket.id.in_(ticket_ids)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--messages", type=int, default=120)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--staff", type=int, default=20)
    ap.add_argument("--requests", type=int, default=600)
    a = ap.parse_args()
    from app.infra.kv import breaker_reset, client
    breaker_reset("llm")
    r = client()   # start from clean per-chat draft counters so earlier runs do not distort the result
    if r is not None:
        for k in r.scan_iter("rl:draft:*"):
            r.delete(k)
    report = {"run_at": now().isoformat()}
    report["customer_burst"] = burst = customer_burst(a.messages, a.workers)
    ids = burst.pop("_ticket_ids")
    breaker_reset("llm")
    report["staff_load"] = staff_load(a.staff, a.requests)
    report["redis_outage"] = redis_outage()
    cleanup(ids)
    report["cleanup"] = f"removed {len(ids)} load-test tickets and all temporary users"
    (PROJECT_ROOT / "logs" / "load_test_report.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
