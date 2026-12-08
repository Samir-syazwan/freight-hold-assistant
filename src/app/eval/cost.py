"""Cost per run, from MEASURED tokens (ai_traces) and measured embedding tokens.

1. Runs the staff chatbot on the RAG test questions (local model) to measure chat tokens.
2. Reads every model call traced since `since` (drafts from the message evaluation + chat).
3. Measures embedding tokens for real query texts with Ollama's prompt_eval_count.
4. Prices the same token counts locally (electricity) and on cloud models (comparison).
Usage: PYTHONPATH=src python -m app.eval.cost --since 2026-12-08T00:00 -> logs/cost_measured.json
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from datetime import datetime, timezone

import httpx
from sqlalchemy import select

from app import models as M
from app.config import PROJECT_ROOT, get_settings
from app.db import SessionLocal

# Prices (USD per 1M tokens) - sources and dates in docs/cost_estimate.md
CLOUD = {"Claude Haiku 5.5": (0.10, 0.50), "Claude Sonnet 5.5": (2.00, 10.00), "OpenAI gpt-5-mini": (0.25, 2.00)}
USD_MYR = 4.20            # assumption: in line with the 2026 rates in LEGACY_CHARGES (4.16-4.24)
TARIFF_MYR_KWH = 0.4907   # TNB average base tariff 45.40 sen + AFA +3.67 sen (Sept 2026)
LAPTOP_WATTS = 60         # assumption: laptop with RTX 2050 under GPU load


def run_chat_sample(n: int) -> None:
    from app.chat.bot import kb_answer
    from app.privacy.dictionary import build_masker
    qs = json.loads((PROJECT_ROOT / "eval" / "rag_questions.json").read_text(encoding="utf-8"))["test"][:n]
    with SessionLocal() as db:
        m = build_masker(db)
        user = db.scalar(select(M.User).where(M.User.role == "ops_exec"))
    for q in qs:
        kb_answer(user, q["q"] + " ", m)   # trailing space -> fresh cache key, real model call


def embedding_tokens(texts: list[str]) -> list[int]:
    s = get_settings()
    out = []
    for t in texts:
        r = httpx.post(f"{s.ollama_base_url}/api/embed", json={"model": s.embedding_model, "input": [t]}, timeout=60).json()
        out.append(int(r.get("prompt_eval_count") or 0))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True)
    ap.add_argument("--chat", type=int, default=12)
    a = ap.parse_args()
    since = datetime.fromisoformat(a.since).replace(tzinfo=timezone.utc)
    t0 = time.time()
    run_chat_sample(a.chat)
    chat_wall = time.time() - t0
    with SessionLocal() as db:
        traces = list(db.scalars(select(M.AiTrace).where(M.AiTrace.ts >= since, M.AiTrace.outcome.in_(["ok", "invalid"]))))
        tickets_with_draft_calls = len({t.ticket_id for t in traces if t.ticket_id})
        ticket_texts = [t.text_masked for t in db.scalars(select(M.Ticket).limit(12))]
    by = {}
    for t in traces:
        kind = "draft" if (t.prompt_version or "").startswith("draft") else "chat"
        b = by.setdefault(kind, {"calls": 0, "tin": [], "tout": [], "sec": []})
        b["calls"] += 1
        b["tin"].append(t.tokens_in or 0)
        b["tout"].append(t.tokens_out or 0)
        b["sec"].append(t.seconds or 0)
    emb = embedding_tokens([q for q in ticket_texts if q][:12] or ["Why is my container held?"])
    emb_q = statistics.mean(emb) if emb else 0
    kb_chunks_tokens = None
    with SessionLocal() as db:
        chars = sum(len(c.masked_text) for c in db.scalars(select(M.KbChunk)))
        kb_chunks_tokens = round(chars / 4)   # index build estimate (~4 chars/token)
    res = {"measured_since": a.since, "chat_sample_wall_seconds": round(chat_wall, 1),
           "embedding_tokens_per_query_mean": round(emb_q, 1), "index_build_tokens_estimate": kb_chunks_tokens, "kinds": {}}
    for kind, b in by.items():
        mean_in, mean_out, mean_s = statistics.mean(b["tin"]), statistics.mean(b["tout"]), statistics.mean(b["sec"])
        row = {"calls": b["calls"], "tokens_in_mean": round(mean_in), "tokens_out_mean": round(mean_out),
               "tokens_in_total": sum(b["tin"]), "tokens_out_total": sum(b["tout"]),
               "seconds_mean": round(mean_s, 2), "local_kwh_per_call": round(LAPTOP_WATTS * mean_s / 3600 / 1000, 6),
               "local_myr_per_call": round(LAPTOP_WATTS * mean_s / 3600 / 1000 * TARIFF_MYR_KWH, 6), "cloud_myr_per_call": {}}
        for name, (pin, pout) in CLOUD.items():
            usd = mean_in / 1e6 * pin + mean_out / 1e6 * pout
            row["cloud_myr_per_call"][name] = round(usd * USD_MYR, 6)
        res["kinds"][kind] = row
    res["draft_calls_per_drafted_ticket"] = round(by.get("draft", {"calls": 0})["calls"] / max(1, tickets_with_draft_calls), 2)
    (PROJECT_ROOT / "logs" / "cost_measured.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
