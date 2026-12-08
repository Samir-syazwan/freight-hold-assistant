# AI harness notes

How model calls are built, checked, limited and traced. Code references are relative to `src/app/`.

## Where AI is used (and where it is not)

| Step | AI? | Why |
|---|---|---|
| Cause of hold, timeline, evidence | No - rules in `analysis/` | Must be explainable and never invented |
| D&D days, amounts, split by cause/party | No - `analysis/dd.py` | POL-01 s2.4: calculated by the system, never by an assistant |
| Document reading, OCR, mismatches | No (local OCR + rules) | Deterministic, auditable |
| Retrieval of procedures/cases | Embeddings only (local `bge-m3`) | Meaning search; hybrid with BM25 |
| Customer reply wording (EN/BM) | Yes - local `qwen3.5:4b` | Language only, from numbered facts |
| Staff chatbot answer wording | Yes - same model | Summarises retrieved sections only |
| Decision draft vs manual hand-over | No - `agent/pipeline.py` | Policy (POL-02 s1, s5.1) in code |
| Approval / sending | No - a person, then `telegram/sender.py` | Human in the loop |

## Prompts and versioning

- Prompts are files in `prompts/` (`draft_reply_v2.md`, `staff_chat_v2.md`; v1 kept for history).
- `agent/llm.py` loads the file, stores `prompt_version` and a SHA-256 prefix (`prompt_sha`) with every draft
  (`tickets.draft_meta`) and every model call (`ai_traces`). Changing a prompt means a new file/version; old
  drafts stay traceable to the exact text that produced them.
- v1 -> v2 change: added a glossary after v1 expanded "D&D" as "damage and delay".

## Inputs: data minimisation and injection defence

- The model receives only **numbered facts** built by code from the masked analysis
  (`agent/facts.py`) plus the **masked** customer message in a delimited `<<< >>>` block labelled untrusted.
- Messages that try to instruct the system, ask for personal data, threaten legal action or complain
  about money never reach the model (POL-02 s5.1 -> manual).
- The model has no tools and no write access; its output is only ever a draft for a person.

## Structured outputs and validation

- Ollama JSON-schema output (`format`), schema in `agent/llm.py` / `chat/bot.py`.
- `agent/validate.py` (drafts): schema; cited facts exist; required facts answered (cause / D&D / documents);
  no numbers, dates, references or capitalised names that are not in the facts; no promises of dates, waivers
  or refunds (POL-02 s3); no e-mail / phone / NRIC patterns; no other customers' references.
- `chat/bot.py` (chatbot): citations must be retrieved section ids; numbers must appear in the sources.

## Retries, fallbacks, guardrails

| Failure | Handling |
|---|---|
| Invalid draft | 1 retry with the checker's feedback, then deterministic fact-only template (`agent/templates.py`) |
| Model error / timeout | retry once on connection errors / 5xx; counts towards the circuit breaker |
| Model repeatedly failing | circuit breaker (`infra/kv.py`): 3 failures in 60 s -> open 120 s; calls fail fast -> templates |
| GPU busy | one shared slot (`LLM_MAX_CONCURRENCY=1`); wait at most `LLM_TIMEOUT_S`, then fallback |
| Chatbot model down | answer = quoted current procedure sections with links |
| Embedding model down | KB search degrades to BM25 with its own dev threshold; marked `degraded` |
| Pipeline exception | ticket goes to "Manual reply needed" with the reason - never lost |
| Unsafe reply edited by staff | disclosure guard blocks other customers' references / unlinked chats |

## Tracing

- `ai_traces` (one row per call): time, model, prompt version + hash, hash of the masked input (never the text),
  tokens in/out, seconds, outcome (`ok`, `invalid`, `error`, `busy`, `circuit_open`), validation errors, ticket id.
- `GET /api/traces` (supervisor/admin): per prompt version - calls, invalid/error rate, median latency.
- Ticket events (`ticket_events`) and the hash-chained audit log record who approved, edited and sent.
