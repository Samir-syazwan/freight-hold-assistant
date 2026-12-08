# PROGRESS – Freight Hold Assistant

"Today" in the scenario: **20 Nov 2026**. Sources: `ASSIGNMENT_BRIEF.md` (brief, local only), `GRADING_CRITERIA_STUDENT.md`, `CLAUDE.md`.

## Development plan (phases)

| # | Phase | Key outputs | Grading |
|---|-------|-------------|---------|
| 1 | Foundation | Repo layout, `.env` config, Postgres (Docker), FastAPI skeleton, health check | – |
| 2 | Data ingestion & cleaning | Parsers for LEGACY_* reports, SE16 tables, Ops_Tracker.xlsx, emails, REF_*; normalise container/B-L/job IDs; load to Postgres; record linking | A, B |
| 3 | Privacy gateway | PII detection/masking (structured, free text, OCR, images), token vault, re-identification for staff, leak test | D |
| 4 | Documents | Text PDF extraction, local OCR (rotation/quality), bundle splitting, doc→job linking, mismatch detection | C |
| 5 | Shipment analysis | Cause rules + evidence + timeline; D&D calculator in Python (free time, tariff, split by cause/party); "insufficient evidence" | B |
| 6 | RAG | Masked index (ChromaDB) of current procedures + closed cases, page-level citations & links, keyword baseline comparison | K |
| 7 | Auth & roles | Staff login, server-side RBAC (exec/supervisor/admin), audit log | E |
| 8 | Telegram & tickets | Bot (configurable API base), chat-customer linking, ticket lifecycle, agent drafts, approve/edit/reject, send only after approval, idempotent intake | L, E, F |
| 9 | Notifications & chatbot | Pending-count in UI, overdue email reminders (one per ticket, restart-safe), read-only staff chatbot | L |
| 10 | Streamlit UI | Role screens, evidence/citation views, supervisor dashboard | E, L, bonus |
| 11 | Harness & load | Structured outputs, validation, guardrails, retries/fallbacks, tracing + prompt versions, rate limits/queue/cache, load test | F, G |
| 12 | Evaluation & docs | Test set, metrics, error analysis, cost per run, time saved, privacy note/DPIA, design doc, README, video | A, H, I, J |

## Completed
- **Phase 1 – Foundation**
  - Layout: `src/app/` (code), `docs/`, `prompts/`, `logs/`, `tests/` (per `GITHUB_GUIDE.md`).
  - `.gitignore` excludes data, `.env`, indexes, vault, PDFs/Excel/emails.
  - `.env.example` + `src/app/config.py` (pydantic-settings, all settings from env).
  - `docker-compose.app.yml`: PostgreSQL 16 on `127.0.0.1:5433` (separate from the legacy compose file).
  - `src/app/db.py`: SQLAlchemy engine/session, `init_db()`; `src/app/main.py`: FastAPI with `/health` (checks DB).
  - Tests: `tests/test_health.py`.
- **Phase 2 – Data ingestion & cleaning** (`src/app/ingest/`, `src/app/models.py`)
  - `normalize.py`: job/B-L/container normalisers (ISO 6346 check digit), comma-decimal + trailing-minus amounts, multi-format dates.
  - `legacy.py`: job list (paged fixed-width), container list, charges (USD×rate→MYR, totals cross-checked), SE16 tables, REF files (incl. rolled-export storage rule parsed from its text line).
  - `tracker.py`: 5 sheets mapped via header synonyms; combined "Status / Remarks" split.
  - `emails.py`: .eml headers/body + extracted refs. `link.py`: party matching, email→job linking, tracker vs job-system checks.
  - `run.py`: `PYTHONPATH=src python -m app.ingest.run` — truncate + reload in one transaction; prints counts only.
  - Loaded: 100 jobs, 167 containers, 693 charges, 100 customs, 49 permits, 44 parties, 94 tracker rows, 575 emails, 792 email links; all charge totals reconcile; all jobs matched to a party; 0 tracker conflicts.
  - 24 `data_issues`: 8 unknown job nos. in emails (never guessed; hint given when other refs resolve), 16 emails whose refs point to 2 jobs → `email_links.conflict = true`.
  - Tests: `tests/test_ingest.py` (synthetic data only), 27 passing.

- **Phase 3 – Privacy gateway (text)** (`src/app/privacy/`)
  - `vault.py`: token `[TYPE_<10 hex HMAC>]`, deterministic per value; originals Fernet-encrypted in `pii_vault`. Keys `PII_VAULT_KEY`, `PII_HMAC_KEY` in `.env`.
  - `masker.py`: regex (email, NRIC, passport, MY/intl phone, bin/binti/a/l/a/p names, greetings, signatures) + dictionary of known people/orgs with name variants; never re-masks tokens.
  - `dictionary.py`: dictionary from local sources only (party master, email headers, tracker PIC/contacts, Telegram contacts).
  - `records.py`: allow-list policy per table (KEEP/TEXT/token/DOMAIN/DROP); unlisted fields and unknown tables refused. NRIC, phone, address, reg no., contacts never leave the DB.
  - `reid.py`: staff re-identification of PERSON/ORG/EMAIL/PHONE; ID (NRIC) never re-identified; returns revealed tokens for audit.
  - `leaktest.py`: `PYTHONPATH=src python -m app.privacy.leaktest` → `logs/leak_test_report.json` (counts/locations only). Result: 825 items (parties, jobs, tracker, 575 emails, sample messages), **0 leaks** (exact, name-part, pattern and compacted-name checks).
  - Tests: `tests/test_privacy.py`; 39 tests passing in total.

- **Phase 4 – Documents + OCR/image privacy** (`src/app/docs/`, `src/app/privacy/ocr_filter.py`)
  - `extract.py`: text layer (PyMuPDF) or local OCR (RapidOCR/ONNX, bundled models, offline); orientation (90/270 by box shape, 180 by title position); low-confidence pages retried at 300 dpi.
  - `cache.py`: `python -m app.docs.cache` — OCR once per file hash into `document_pages` (221 OCR pages ≈ 6.5 min).
  - `classify.py`: fuzzy title classification, bundle splitting (13 bundles → B/L+INV+PL), ID-card detection.
  - `fields.py`: label→value by geometry (handles 2-column OCR order, skew, empty blocks); robust number parsing.
  - `run.py`: `python -m app.docs.run [--redact]` — 500 docs; link by job/B-L/form/permit/invoice→PL/containers with priority + conflict flag; 451 linked, 49 unlinked (9 ID cards, 40 poor OCR) → manual.
  - `mismatch.py`: party/weight/packages/quantity across docs + B/L/containers vs job. Verdicts: mismatch / cosmetic / ocr_uncertain. Result: 13 real mismatches (7 weight, 6 consignee "…Industries Sdn Bhd"), 9 ocr_uncertain, 29 cosmetic ignored.
  - Privacy: OCR text masked with fuzzy matching, then **default-deny filter** (only known non-personal vocabulary, identifiers, tokens survive; rest → `[UNREADABLE]`). ID-card docs: text withheld entirely, fields empty, page fully blacked. Masker gained address, bank a/c, vehicle plate, labelled-name (Driver/Attn/Signed) detectors.
  - `redact.py`: redacted PNGs in `data/redacted/` (PII lines, unreadable lines, signature areas, low-conf handwriting boxed). `verify_redaction.py` re-OCRs redacted images: 69 pages incl. 9 ID cards → **0 readable PII**.
  - Leak test now covers documents + mismatch values: **1,376 items, 0 leaks**.
  - `quality.py`: OCR proxy metric — containers with valid check digit 180/189, B/L found in job system 107/114.
  - Tests: `tests/test_docs.py` + privacy additions; 67 passing.

- **Phase 5 – Shipment analysis + D&D** (`src/app/analysis/`, `src/app/api/shipments.py`)
  - `causes.py`: 17 causes (11 import, 6 export); payer + D&D effect + citation taken from current SOPs/POL-01.
  - `signals.py`: email patterns, bilingual tracker-remark patterns, timeline events, stated dates ("next sailing 11/07").
  - `engine.py`: evidence (emails without conflicting refs, remarks, SE16 fields, notices, doc mismatches) → timeline → holds (first dated signal → first resolving event; open → today) → primary cause → POL-01 split; flags: NOT_ENOUGH_EVIDENCE, UNATTRIBUTED_DAYS, OVERLAPPING_CAUSES, INFERRED_PERIOD, UNDATED_SIGNALS, CONFLICTING_REFERENCES, BILLING_DISCREPANCY, STORAGE_UNVERIFIED. Output masked.
  - `dd.py`: tariff tiers per container, open containers accrue to 20 Nov 2026, POL-01 s2.2/2.3 attribution, TAR-01 s4.1 storage.
  - API: `GET /api/shipments/{job|B/L|container}/analysis` (input validated; ambiguous refs return candidates). Auth added in Phase 7.
  - `selfcheck.py` (dev check, not final eval): D&D = carrier invoice emails **39/39**; billed DEM/DET/STO lines 113 match, 1 description day-count error (IM260091), 7 storage lines unverifiable; 54/58 charged jobs have a cause, 39 fully attributed; 6 honest NOT_ENOUGH_EVIDENCE.
  - Leak test now also covers all 100 analyses: 1,476 items, 0 leaks. Tests: `tests/test_analysis.py`; 92 passing.

- **Phase 6 – RAG: procedures + closed cases** (`src/app/rag/`, `src/app/api/kb.py`)
  - Embeddings: **local Ollama `bge-m3`** (multilingual, 1024-d); vector store ChromaDB in `index/chroma` (git-ignored).
  - `chunk.py`: procedures per numbered section (with subsections), cases per section; doc code, version, status, section, page kept. Case headers (customer, handler) are not indexed. Case quality labels: 28 incomplete, 11 bad practice.
  - `index.py`: `python -m app.rag.index` — mask → embed → Chroma + `kb_chunks` (1,205 chunks, 35 s). Superseded procedures stored with status and filtered in every query.
  - `search.py`: `search_kb` = hybrid (semantic + BM25, reciprocal-rank fusion); two-signal answer gate (`sem ≥ 0.555` or `sem ≥ 0.458 and BM25 ≥ 7.14`, derived on dev) else "No matching procedure or case."; cases returned as history with warnings.
  - API: `GET /api/kb/search?q=` and `GET /files/{procedures|closed_cases}/{file}` (whitelist from register/index; links end in `#page=N`).
  - `compare.py` + `eval/rag_questions.json` (dev 16 / test 28, EN+BM, paraphrased, out-of-scope): **hybrid** doc Hit@1 1.00, section Hit@3 1.00, MRR 0.90, 0 wrong refusals, 6/6 out-of-scope refused; semantic 0.91 / 0.91 / 0.83; **BM25** 0.68 / 0.64 / 0.60 with 6/22 wrong refusals. Report: `docs/rag_comparison.md`.
  - Leak test now also scans all 1,205 vector-index documents: 2,681 items, 0 leaks. Tests: `tests/test_rag.py`; 98 passing.

- **Phase 7 – Sign-in, roles, audit** (`src/app/auth/`, `src/app/api/auth.py`, `src/app/api/admin.py`)
  - Passwords: scrypt (stdlib) + salt; policy ≥10 chars mixed; lockout 5 fails → 15 min; login errors never reveal whether a user exists.
  - Sessions: opaque bearer tokens (only SHA-256 stored), 8 h expiry, logout + role change/disable revoke sessions.
  - Authority: `PERMISSIONS` role→permission map, enforced by `require(perm)` on every endpoint. ops_exec / supervisor: shipments, KB, case files, re-identify, tickets; supervisor also reassign/overdue/approval history; admin: users, Telegram links, procedures, full audit — **no** shipment evidence, closed-case files or approvals.
  - Audit log: append-only (Postgres triggers block UPDATE/DELETE/TRUNCATE) + SHA-256 hash chain (`verify_chain`); logs logins, denials, shipment views, KB searches (query length only), file opens, re-identification (token count/types, never values), user and procedure changes.
  - Signed, expiring (1 h) per-user links for cited PDFs so `#page=N` works in the browser; role re-checked on open.
  - Admin: user CRUD (`/api/admin/users`), procedure upload (`/api/admin/procedures`: 10 MB limit, `%PDF-` magic, must open, server-chosen name, stored under `data/`; previous version → Superseded; reindex in background). Procedure register now lives in `procedure_docs` (seeded from CSV).
  - `/api/reidentify` (audited, ID never revealed). Demo staff: `python -m app.auth.seed` (admin1, sup1, ops1, ops2; passwords generated into `.env`).
  - Tests: `tests/test_auth.py` (role matrix incl. direct requests, signed/tampered/expired links, lockout, logout, append-only + chain, upload safety), shared `tests/conftest.py`; 115 passing.

- **Phase 8 – Telegram, tickets, drafts, approval** (`src/app/telegram/`, `src/app/agent/`, `src/app/api/tickets.py`, `prompts/`)
  - Client: `TELEGRAM_API_BASE` + `TELEGRAM_BOT_TOKEN` (same code for simulator and api.telegram.org); token never logged (httpx logging silenced).
  - Intake: one ticket per update (`update_id` unique) + offset saved in the same transaction → no loss, no duplicates; attachments never downloaded.
  - Chat links: admin-only `/api/admin/telegram-links` (+ audited CSV import). Ownership = link party = job party.
  - Agent (`pipeline.py`): unlinked → fixed POL-02 s1.2 reply; POL-02 s5.1 triggers (injection, personal-data request, legal threat, money complaint), attachments, no/unclear reference → manual; reference of another customer → fixed "not found under your account" (no disclosure); weak/inferred evidence, NOT_ENOUGH_EVIDENCE, unexplained D&D days, overlaps, billing mismatch → manual with reason.
  - Drafting: numbered masked facts (cause, payer with procedure citation, documents only while open, D&D figures/split; fixed Malay terms) → local **qwen3.5:4b** via Ollama with JSON schema; prompt `prompts/draft_reply_v1.md` (version + hash stored per draft). Guardrails: schema, cited facts exist, required facts answered, no numbers/names/refs outside facts, no date/waiver/refund promises, no PII patterns; 1 retry with feedback, then deterministic fallback.
  - Review API: list/view (ops: own+unassigned; supervisor: all, overdue), claim, approve (with edit → diff), reject, manual reply, reassign (supervisor), close; optimistic versioning; disclosure guard blocks other customers' references and any reference to unlinked chats. Admin cannot approve.
  - Sender: only path to `sendMessage`; re-checks approval + link; marks `sending` before the call (at-most-once; stuck rows need a person); DB CHECK forbids Approved/Sent without approver.
  - Worker: `python -m app.telegram.worker` (poll → draft → send).
  - E2E on simulator (12 sample messages): 8 drafts (5 LLM, 2 fixed, 1 fallback before fixes → all LLM after), 4 manual (injection+PII request, no reference, 2 inferred evidence); approvals sent exactly 3 replies, re-run sent none.
  - Leak test incl. tickets: 2,693 items, 0 leaks. Tests: `tests/test_tickets.py`; 135 passing.

- **Phase 9 – Notifications + staff chatbot** (`src/app/notify/`, `src/app/chat/`, `src/app/api/chat.py`)
  - Sign-in and `/api/auth/me` return the user's pending-review / overdue / manual counts (role-scoped; none for admin); `/api/tickets/pending-count`.
  - Reminders: `REVIEW_REMINDER_MINUTES` (default 120). Draft waiting longer → one email to the assignee (or all active ops if unassigned) + supervisors via SMTP 127.0.0.1:1026. `ticket_reminders.ticket_id` unique in Postgres → one per ticket, survives restarts; email has only ticket number + link (no customer data). Runs in the worker loop or `python -m app.notify.reminders --loop`. Verified in the test mailbox with 1 minute: 5 emails, re-run/restart sent none.
  - Chatbot `POST /api/chat` (all staff roles; read-only): procedure answers from current procedures via local LLM with validated citations (cited ids must be retrieved sections, numbers must appear in sources) → extractive fallback; signed page links; closed cases listed as history with cause/action/outcome (bad-practice actions hidden; admin sees no cases); ticket questions (status, handler, approver, overdue) within role; admin refused for tickets; action requests refused; question text not logged.
  - Prompt versions: `staff_chat_v2`, `draft_reply_v2` (v2 adds a glossary after v1 expanded "D&D" as "damage and delay").
  - Tests: `tests/test_notify_chat.py`; 143 passing. Leak test 0.

- **Phase 10 – Streamlit staff interface** (`src/ui/`; `.claude/launch.json` runs `api` on 8010 and `staff-ui` on 8501)
  - UI talks only to the API over HTTP with the session token (no backend imports, no DB) → all authority stays server-side.
  - Sign-in; sidebar pending/overdue counter refreshed every 30 s with "Open pending drafts"; toast at sign-in; `?ticket=ID` deep link (reminder emails).
  - Ops/supervisor: Tickets (filter, overdue, re-identified customer text + draft via audited `/api/reidentify`, masked-view toggle, sources with procedure links, analysis flags, similar cases as history, approve as is / with edits (diff only when text changed), reject, manual reply, claim, supervisor reassign, history); Shipments (cause, flags, holds + evidence, timeline, D&D per container and by cause/party, billed vs calculated, storage, documents + mismatches; optional name reveal); Assistant chat.
  - Supervisor: dashboard (status, drafted vs manual, edits, median minutes to reply, manual reasons, causes across shipments and tickets, approval history, chain status).
  - Admin: users & roles, Telegram links (+ import), procedure upload, audit log.
  - New read APIs: `GET /api/shipments/{ref}/documents`, `GET /api/dashboard`, `GET /api/tickets/handlers`.
  - Tests: `tests/test_ui.py` (AppTest renders every page per role against the running API; admin forced onto Shipments is refused by the API; read-only). 155 passing, leak test 0.

- **Phase 11 – Load management + AI harness** (`src/app/infra/kv.py`, `src/app/agent/trace.py`, `src/app/ops/loadtest.py`, `docs/load_and_resilience.md`, `docs/ai_harness.md`)
  - Redis 7 in `docker-compose.app.yml` on 127.0.0.1:6390 (6379/6380 used by other local stacks); in-process fallback if down. PostgreSQL stays the source of truth.
  - Rate limits: sign-in 10/min/IP, API 120/min/user, AI drafts 5 per chat per 10 min (extra → person, never dropped).
  - Queue: `FOR UPDATE SKIP LOCKED` → parallel workers safe. Caches: query embeddings, KB results, analyses (versioned invalidation).
  - Resilience: one GPU slot, retries with backoff, circuit breaker (3 fails/60 s → open 120 s) → template/quoted fallbacks; embeddings down → BM25-only search (dev threshold 7.59).
  - Tracing: `ai_traces` per model call (prompt version + hash, model, input hash, tokens, latency, outcome, validation errors, ticket); `GET /api/traces`.
  - Load test (final): 120 burst messages → 120 tickets, each processed exactly once by 3 workers, 0 sent without approval; 600 staff requests from 20 users → 600 OK, 47.6 req/s, p95 913 ms; Redis outage OK. Found and fixed 3 concurrency bugs (DB pool, Chroma client race, vault race).
  - Tests: `tests/test_load.py`; 162 passing. Leak test 0.

- **Phase 12 – Evaluation, cost, time saved, documentation** (`src/app/eval/`, `eval/`, `docs/`)
  - Test sets built after the system: 38 hand-labelled jobs (masked dossiers, labelled before running), 30 unseen-wording sentences, 31 held-out customer messages, 24 synthetic document sets with injected mismatches.
  - Results: causes 38/38 (0 invented), unseen wording 23/26, D&D 39/39 invoices, mismatch recall 1.00 (OCR precision 0.90), citations 66/66, draft-vs-manual 31/31, leaks 0. Report: `docs/evaluation_report.md`.
  - Fixes found by evaluation (before/after kept in `logs/*_before_*`): semantic cause fallback (`analysis/semantic.py`, 0/26 → 23/26), OCR orientation ranking (bundles 16/24 → 24/24), status questions no longer blocked by NOT_ENOUGH_EVIDENCE, fixed Malay period wording, haulier payer condition, future stated dates keep holds open.
  - Cost (`app.eval.cost`, measured tokens from `ai_traces`): draft 600/101 tokens, chat 483/56; local RM 0.00014 per message, ≈RM 0.007/day at 40 messages + 30 questions; cloud comparison with sourced prices. `docs/cost_estimate.md`.
  - Time saved: 30 → 1.3 min per drafted question (96%), 84% including manual hand-overs. "After" measured on the prototype: timed review session, 4 tickets in 4 min 10 s (1.0 min each), draft ready median 19 s (`app.eval.timing`). `docs/time_saved.md`.
  - Docs: `docs/design.md` (users, flow, Mermaid architecture with privacy boundary, AI vs code vs person), `docs/privacy.md` (data map, gateway, TIA, retention, breach plan, DPIA, PDPA 2024 sources), `docs/security.md`, `README.project.md`, `LICENSE` (MIT), `logs/run_log_masked.md`, completed `.env.example`.
  - `app.privacy.publish_check`: scans every publishable file (docs, src, tests, eval, prompts, whitelisted logs) for known PII, patterns and Telegram chat ids → found and removed 2 real names and 1 company name in comments/tests and chat ids in the eval file (now `party` ids resolved at run time); now 0 findings. `.gitignore` publishes only whitelisted masked logs.

- **Gap closure (after the audit)**
  - `app/privacy/retention.py`: finished tickets older than `RETENTION_RAW_TEXT_DAYS` (365) keep only masked text; AI traces older than `RETENTION_TRACE_DAYS` deleted; daily in the worker; audited (counts only). `tests/test_retention.py`.
  - Telegram privacy notice (EN/BM) appended to the first draft a chat receives, so the reviewer approves it with the reply. `tests/test_privacy_notice.py`.
  - Document review: `GET /api/documents/review`, `POST /api/documents/{id}/link`, `POST /api/documents/mismatches/{id}/decide` (ops/supervisor, audited, analysis cache invalidated; ID-card text withheld) + Streamlit page "Document review". `tests/test_doc_review.py`. 167 tests passing.

## Pending
- Published at the public GitHub repository (MIT licence). Demo video (98 s, captions, masked screens) uploaded through the README editor; reviewer time measured on the prototype.
- **User actions left:** push the last commit (video player line, `.gitignore`); hand in `SamirSyazwan_Capstone2.txt`; prepare for the live demo (questions not tuned on, explain the code).
- Optional: own Telegram bot via BotFather (the simulator meets the brief); bonus local-vs-cloud quality comparison (only a cost comparison exists).
- Designed only: TLS proxy / deployment, vault-token and audit-log purging.

## Decisions
- Legacy `docker-compose.yml` left untouched; our services live in `docker-compose.app.yml`.
- Postgres host port 5433 (5432/6379 may clash with other local stacks); bound to 127.0.0.1 only.
- Tables created with `Base.metadata.create_all` (no Alembic) to keep dependencies minimal.
- Data paths (`EXPORTS_DIR`, `COMPANY_FILES_DIR`) are settings; data is never committed.
- No legacy DB access: only `exports/` and `company_files/` are used.
- Job list header is misaligned with data; rows parsed by pattern (customer name = fixed 21 chars, truncated).
- Customer→party: full name from tracker if exact, else unique prefix match on truncated name; ambiguity → NULL + issue.
- **Assumption:** carrier = B/L prefix when it equals a carrier code in `REF_carrier_free_time_and_tariff.csv`.
- Some emails carry a wrong job no. while their containers belong to another job (deliberate traps). Links are kept for every resolvable ref and flagged `conflict`; unknown refs are never auto-corrected. Phase 5 must not treat conflicting emails as evidence without review.
- PII tables tagged `info={"pii": True}`: `parties`, `tracker_entries`, `emails`. Stored locally only; Phase 3 masks before any AI use.
- During development, the party master was inspected only as masked shapes (no values) to keep personal data out of the AI assistant.
- All party names are tokenised as ORG (sole proprietorships carry personal names; AI does not need any customer name). Staff names are tokenised as PERSON.
- Single-word name parts are masked only in Title/UPPER case (avoids "as soon as possible" → token); leak test uses the same rule.
- Email addresses → domain only if internal/carrier/terminal/generic; other domains → ORG token (a sole-trader domain can contain a name).
- Limitation: the leak test's ground truth comes from the same local sources as the dictionary; pattern and name-part checks reduce this dependence. Unknown names are covered only by patterns.
- OCR engine: RapidOCR (pip, bundled ONNX models) instead of Tesseract (not installed; no system install needed). All document processing is local.
- Otsu/CLAHE preprocessing tested and rejected: higher confidence but dropped ~85% of lines and every valid identifier (confidence ≠ correctness).
- ~38 OCR pages are genuinely poor (blur, low contrast, ±3° skew); their docs are marked LOW QUALITY and name differences on them become `ocr_uncertain`, never a "fact".
- OCR can drop words (line splits) but not invent them: a shorter party name on an OCR copy → `ocr_uncertain`; an extra word → real mismatch.
- A B/L number must carry a known carrier prefix (otherwise it is a misread container).
- The AI never receives page images — only `documents.masked_text`. Redacted images are for staff screens/demo only.
- Dev note: one survey printed partially garbled OCR (names/addresses) to the coding assistant before the default-deny filter existed; inspection since then uses masked + filtered text or shapes only.
- D&D day count (TAR-01 says "starts on the day of discharge"): days used = end − start, chargeable = used − free. Confirmed on all billed lines and 39 carrier invoices, not assumed.
- **Assumptions (analysis):** hold = first dated signal → first resolving event (release / approval / gate date / stated date); holds are clipped to the container's D&D period before POL-01 s2.2; tracker remarks are undated → corroboration only, except a single remark-only cause gets the structural window of its phase (marked `inferred`); emails referencing two jobs are not used as evidence. POL-01 has no rule for overlapping causes → flagged for supervisor, never split silently.
- Late documents / VGM affect both detention and storage (SOP-EXP-01 s6.1); rolled cargo affects storage only (after gate-in).
- Causes, payers and the arithmetic are plain code; the AI (Phase 8) will only phrase answers from this structured, masked result.
- RAG embeddings run locally (user choice: Ollama bge-m3) → no text leaves the machine for indexing or queries. OpenAI embeddings were considered (cross-border transfer of masked text) and not used.
- A single cosine threshold could not separate in-scope from out-of-scope on dev (0.505 vs 0.508), so the answer gate requires keyword agreement in the grey zone. The test split was never used to set thresholds; one dev-set extension was made after a false refusal seen in manual testing.
- Cited PDFs are served unmodified to staff (closed cases contain personal data) → the file endpoint must sit behind sign-in (Phase 7).
- Roles: admin deliberately cannot read shipment analyses or closed-case PDFs (data minimisation) and cannot approve replies; supervisor sees only ticket/privacy entries of the audit log. Added permission `reidentify` for all staff roles (ID numbers never revealed).
- No JWT/OAuth library: opaque DB sessions are revocable and simpler to explain; scrypt avoids a hashing dependency.
- Drafting model local (qwen3.5:4b, ~5 s warm, ~20 s after a model swap on the 4 GB GPU): customer text never leaves the machine. A small model mistranslated terms → fixed Malay wording per cause/payer, and validator checks for unsupported names and unanswered required facts. Reviewer remains the final check (POL-02 s2.2).
- **Assumption:** legacy status codes mapped for customers: HLD on hold, QRY under query, REL released, CLS completed, OPN open, BKD booked.
- One ticket per message (follow-ups are new tickets). Unlinked senders get the policy reply (still approved by staff).
- Reminder recipients: unassigned drafts go to all active operations executives + supervisors (the brief says "the reviewer"; with no assignee the whole review team is the reviewer). Admin may use the chatbot for procedures only.
- API port moved from 8000 to **8010** (a Docker container holds 8000); `PUBLIC_BASE_URL` and `STAFF_API_URL` follow.
- Approving drafts in the UI is left to a person: automated tests cover the approve path only on throwaway tickets.
- Redis is an accelerator only (limits, caches, slot, breaker); losing it loses no message. DB pool 20+20 after the load test.
- Load-test burst uses an unreachable model on purpose to prove degradation; real drafting is ~5 s/ticket on the 4 GB GPU.
- Schema changes: no migrations; ingestion tables are fully rebuilt (drop a changed table, then re-run ingest).

## How to run (dev)
```
docker compose -f docker-compose.app.yml up -d      (PostgreSQL 5433 + Redis 6390)
python -m venv .venv && .venv\Scripts\activate && pip install -r requirements.txt
copy .env.example .env
set PYTHONPATH=src && python -m app.ingest.run
python -m app.docs.cache && python -m app.docs.run --redact
ollama pull bge-m3 && python -m app.rag.index && python -m app.rag.compare
python -m app.auth.seed
python -m app.telegram.worker        (separate terminal; needs legacy compose up for the simulator)
python -m app.privacy.leaktest && python -m app.docs.verify_redaction 60
python -m app.ops.loadtest           (load + resilience report)
python -m app.eval.causes_eval / paraphrase / synth_docs / messages_eval / cost   (evaluation)
python -m app.privacy.publish_check  (before every push)
uvicorn app.main:app --app-dir src --port 8010
streamlit run src/ui/app.py         (staff UI on http://127.0.0.1:8501)
pytest -q
```
