# Load management and resilience

Run: `PYTHONPATH=src python -m app.ops.loadtest --messages 120 --workers 3 --staff 20 --requests 600`
(report: `logs/load_test_report.json`; first run before fixes: `logs/load_test_report_before_fixes.json`).
Machine: one laptop, RTX 2050 (4 GB), PostgreSQL + Redis in Docker, local Ollama models.

## Design

| Concern | Mechanism | Code |
|---|---|---|
| No message lost | ticket per Telegram `update_id` (unique) + polling offset in the same transaction; Telegram re-delivers anything not committed | `telegram/intake.py` |
| No message answered twice | one outbox row per ticket (unique); row marked `sending` before the API call; stuck rows need a person | `telegram/sender.py` |
| Queue | tickets with status `New` in PostgreSQL; each worker takes the next with `FOR UPDATE SKIP LOCKED` -> any number of workers, no double processing, no waiting on another's model call | `agent/pipeline.py` |
| Rate limits | sign-in 10/min per IP (+5 failures -> 15 min account lock); 120 API requests/min per user; 5 AI drafts per chat per 10 min (extra messages -> person, never dropped) | `infra/kv.py`, `api/auth.py`, `auth/security.py`, `agent/pipeline.py` |
| Caching | query embeddings (24 h), KB search results and shipment analyses (10 min), versioned and invalidated on re-ingest / re-index | `rag/embed.py`, `rag/search.py`, `analysis/engine.py` |
| One GPU | one shared model slot; wait at most `LLM_TIMEOUT_S`, then fallback | `infra/kv.py`, `agent/llm.py` |
| Timeouts / retries | model 120 s, embeddings 30 s, SMTP 10 s, Telegram 20 s; retry with backoff on transient errors; Telegram send max 5 attempts | `agent/llm.py`, `rag/embed.py`, `telegram/sender.py` |
| Graceful degradation | circuit breaker on the model (3 failures/60 s -> open 120 s) -> fact-only template drafts and quoted procedure sections; embedding model down -> BM25 search; Redis down -> in-process limits/cache; pipeline error -> ticket to a person | `infra/kv.py`, `agent/templates.py`, `rag/search.py` |
| Source of truth | PostgreSQL only; Redis holds no state that can lose a message | `docker-compose.app.yml` |

## Results

Customer burst: 120 messages sent concurrently to the Telegram simulator from all linked chats plus an unlinked
one; 3 worker processes in parallel; model deliberately unreachable (`LLM_MODEL=does-not-exist`) to show degradation.

| Measure | Result |
|---|---|
| Messages -> tickets | 120 -> 120 (120 unique `update_id`s) |
| Processed exactly once / more than once / left unprocessed | 120 / 0 / 0 |
| Drained by 3 workers | 42 s |
| Outcome | 66 drafts for review (43 fact-only fallback, 23 policy templates), 54 to a person (21 by the per-chat rate limit) |
| Model calls | 3 errors, then 40 skipped instantly by the open circuit (no 120 s timeouts per ticket) |
| Replies sent without approval | 0 |

Staff load: 20 concurrent staff users, 600 requests (shipment analysis, KB search, ticket list).

| Measure | Before fixes | After fixes |
|---|---|---|
| Successful responses | 586 / 600 (14 x HTTP 500) | **600 / 600** |
| Throughput | 13.5 req/s | **47.6 req/s** |
| Latency p50 / p95 / max | 364 / 752 / 34,183 ms | 339 / 913 / 3,818 ms |
| KB search p95 | 30,741 ms | 2,621 ms |
| One user, 130 requests in a minute | 22 x 429 | 40 x 429 (limit 120/min) |
| Sign-in brute force, 15 attempts | 10 x 401, then 5 x 429 | same |
| Redis stopped | - | analysis 5/5 OK, KB search OK (in-process fallback) |

## Bugs the load test found (and fixes)

1. **Database pool exhausted** (`QueuePool limit of size 5 overflow 10`): 20 concurrent users plus slow searches held
   every connection for 30 s -> 500s. Fix: pool 20 + 20 overflow, 10 s pool timeout (PostgreSQL allows 100).
2. **ChromaDB client race**: a new client per query; concurrent creation failed inside Chroma's Rust layer.
   Fix: one shared client per process.
3. **Vault race**: the shared masker's token vault was flushed by one request while another added tokens
   (`dictionary changed size during iteration`). Fix: lock + snapshot flush; tokens are put back if the insert fails.
4. Test-harness issues: logging in 20 users over HTTP tripped the per-IP sign-in limit (the limit worked); per-chat
   counters carried over between runs (now reset at test start).

## Limits of this test

- One laptop: the model runs on a 4 GB GPU, so real drafting is ~5 s per ticket and one at a time; the burst used the
  degraded path on purpose. With the model available, 120 drafts would take ~10 minutes - customers still get
  their tickets immediately and staff see them as they are drafted.
- The simulator is local; real Telegram adds network latency and its own rate limits (30 msg/s per bot).
