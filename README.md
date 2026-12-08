# Freight Hold Assistant: Selat Bestari Logistics

Explains why a customer's container is held or delayed and who pays the demurrage and detention (D&D). It works from
the company's own records, drafts Telegram replies that a person approves, and gives staff a read-only procedure
chatbot.

- Author: Muhammad Samir Syazwan bin Jafri

## Problem
Customers and sales staff ask "why is my container held?" and "why was I charged D&D, and whose fault is it?". Today an
operations executive opens the job system, customs portal, permit status, shipping-line emails, scanned documents
and the Excel tracker one by one, then answers from memory of the procedures. That takes about 30 minutes per D&D
question (`docs/time_saved.md`), and answers are often wrong. The job system stores only a status code (`HLD`), not the reason.

## What it does
- **Built and working**
  - ingestion and cleaning of the exports, tracker, emails and PDFs, with job / B/L / container linking
  - local OCR with rotation handling, bundle splitting and document mismatch detection
  - cause, timeline and evidence per shipment; D&D per container in Python (TAR-01, POL-01 split)
  - privacy gateway (masking, default-deny OCR filter, token vault, image redaction) and a leak test
  - RAG over current procedures and closed cases with page-level citations, compared with keyword search
  - Telegram intake → tickets → local-model drafts with guardrails → **human approval** → send once
  - server-side roles (operations executive, supervisor, admin), hash-chained audit log
  - pending-draft counter and a 2-hour email reminder (configurable, one per ticket, survives restart)
  - read-only staff chatbot; supervisor dashboard (response times, causes)
  - rate limits, queue, caches, circuit breaker, tracing with prompt versions; load test
  - evaluation, cost and time measurements
  - retention job (raw customer text of finished tickets after 365 days, old AI traces), Telegram privacy notice in a
    chat's first reply, document review screen (link unlinked documents, decide `ocr_uncertain` mismatches; audited)
- **Designed only:** a TLS reverse proxy / production deployment, purging unused vault tokens and old audit entries,
  a second labeller for the evaluation.

## Demo video
[demo.webm](https://github.com/user-attachments/assets/abccba6e-bbdc-4404-981b-ffc95c310829)

## Telegram demo video
[telegram_demo.webm](https://github.com/user-attachments/assets/9db6c669-7b4d-4bf9-8cd2-1148cf70ab86)



## Architecture
Sources → ingestion / OCR → PostgreSQL → **privacy gateway** → analysis (code) and masked index → local models
(Ollama: bge-m3, qwen3.5:4b) → validator → staff review → Telegram. Nothing crosses the privacy boundary except
approved replies to verified chats. Everything inside the privacy boundary is new; the company had only the
source files. Details: [docs/design.md](docs/design.md#3-architecture-and-data-flow).

```mermaid
flowchart TB
  subgraph SRC["Sources (local files, read-only; never the legacy DB)"]
    EXP["exports/: LEGACY_* job, container, charge reports<br/>SE16 customs/permit tables, REF tariff & free time"]
    XLS["Ops_Tracker.xlsx"]
    EML["Emails (.eml)"]
    PDF["Text + scanned PDFs<br/>(B/L, INV, PL, K1, ID copies)"]
    KB["Procedures (current + superseded)<br/>Closed cases"]
  end
  TG["Telegram<br/>(overseas service)"]
  subgraph LOCAL["Company machine: privacy boundary, nothing below leaves except approved replies"]
    ING["Ingestion + cleaning + linking<br/>(job / B/L / container keys)"]
    OCR["Local OCR (RapidOCR)<br/>+ field extraction + mismatch check"]
    PG[("PostgreSQL<br/>raw data + audit log + tickets")]
    GW["Privacy gateway<br/>masker · default-deny OCR filter<br/>Fernet token vault · allow-list records"]
    AN["Analysis engine (Python)<br/>causes · timeline · holds · D&D"]
    RAG["Masked index<br/>ChromaDB + BM25"]
    subgraph AI["Model zone: sees masked text only"]
      EMB["bge-m3 embeddings (Ollama)"]
      LLM["qwen3.5:4b drafts / chatbot (Ollama)"]
    end
    VAL["Validator + guardrails<br/>+ ai_traces (prompt version)"]
    API["FastAPI: server-side RBAC,<br/>rate limits, signed file links"]
    UI["Streamlit staff UI<br/>(re-identification for staff)"]
    OUT["Outbox sender<br/>(approved only, once)"]
    RD[("Redis: limits,<br/>caches, breaker")]
  end
  EXP & XLS & EML --> ING --> PG
  PDF --> OCR --> PG
  KB --> GW
  PG --> GW --> AN
  GW --> RAG <--> EMB
  AN -- "masked facts" --> LLM --> VAL --> PG
  RAG --> LLM
  TG -- "customer message" --> API --> GW
  PG <--> API <--> UI
  API --- RD
  UI -- "approve" --> OUT -- "approved reply" --> TG
```

## How to run
1. **Prerequisites:** Windows/Linux, Python 3.14 (developed and tested on it), Docker Desktop, Ollama, an NVIDIA GPU
   with ≥4 GB VRAM (CPU works, but slowly).
2. **Install**
   ```
   python -m venv .venv && .venv\Scripts\activate && pip install -r requirements.txt
   docker compose -f docker-compose.app.yml up -d        # PostgreSQL 127.0.0.1:5433, Redis 127.0.0.1:6390
   ollama pull bge-m3 && ollama pull qwen3.5:4b
   ```
3. **Settings:** copy `.env.example` to `.env` and fill in your own values. Generate `PII_VAULT_KEY` with the command
   in the file. Put your BotFather token in `TELEGRAM_BOT_TOKEN`, or keep the simulator URL.
4. **Data (not in this repository):** put the legacy exports in `exports/` and the company files (procedures, closed
   cases, `sample_messages.csv`, `telegram_contacts.csv`) in `company_files/`. The legacy database is never accessed. Then:
   ```
   set PYTHONPATH=src
   python -m app.ingest.run
   python -m app.docs.cache && python -m app.docs.run --redact
   python -m app.rag.index
   ```
5. **Users:** `python -m app.auth.seed` creates `admin1`, `sup1`, `ops1`, `ops2` with **random** passwords written
   only to your `.env`. There are no default passwords. The admin then manages users and Telegram links in the UI.
6. **Start** (three terminals):
   ```
   uvicorn app.main:app --app-dir src --port 8010
   python -m app.telegram.worker          # Telegram polling, drafts, sending approved replies, reminders
   streamlit run src/ui/app.py            # open http://127.0.0.1:8501
   ```
7. **Checks:** `pytest -q`, `python -m app.privacy.leaktest`, `python -m app.privacy.publish_check` (run before every push).

## Example
Customer: *"Hello, why is IM260097 not released yet?"* The system finds the cause DOC_MISMATCH (SOP-IMP-07 s5.1). The
hold has been open since 18 Nov. The evidence is two emails and four document mismatches (consignee name, gross weight
358.5 vs 313.3 kg). The timeline runs arrival notice → K1 → mismatch → discharge. D&D so far is RM 0.00, still
accruing, with free time ending 26 Nov. The draft names the documents needed and waits for approval. Full masked
trace: [logs/run_log_masked.md](logs/run_log_masked.md).

## Roles
| Role | Can | Cannot |
| --- | --- | --- |
| Operations executive | own and unassigned tickets; evidence, citations, cases; approve / edit / reject / manual reply; chatbot | reassign, users |
| Supervisor | all of the above for every ticket + reassign, overdue view, approval history, dashboard | users, links |
| Admin | users and roles, Telegram links, procedure upload, audit log, procedure chatbot | shipment evidence, case files, **approving replies** |

Every rule is enforced in the API (`auth/security.py`), not only hidden in the UI.

## Procedures, cases and citations
Procedures are split per numbered section, keeping the document code, version, status and page. Cases are split per
section and their headers are not indexed. Everything is masked, then embedded locally (bge-m3) into ChromaDB.
Superseded versions are filtered out of every query. Search is hybrid (semantic + BM25) with a two-signal answer gate.
On 28 test questions: hybrid doc Hit@1 1.00 and MRR 0.90 vs keyword-only 0.68 / 0.60, with 6/6 out-of-scope questions
refused. Links open the cited page (`#page=N`) through signed, expiring URLs. Cases are shown as **history**, and
bad-practice actions are hidden. See [docs/rag_comparison.md](docs/rag_comparison.md).

## Privacy and PDPA
All models run on the company machine. They see masked text only, never images, ID numbers or contact details.
OCR text goes through a default-deny filter and ID cards are blacked out. The only overseas service is Telegram,
which carries the customer's own message and the approved reply. Leak test: **2,693 items, 0 leaks**. Redaction check:
0 readable PII on 69 pages, including 9 ID cards. See [Privacy Design Note and DPIA](docs/privacy.md).

## Security, load and AI harness
Scrypt passwords, revocable sessions, role checks on every endpoint, append-only hash-chained audit log, secrets only
in `.env`. Injection attempts go to manual and the models have no tools. Uploads and file links are checked. Load: 120 burst
messages were processed exactly once by 3 workers, 0 sent without approval, and 600 staff requests had p95 0.9 s. The
system keeps working when Redis or the model is down. Notes: [security](docs/security.md),
[load and resilience](docs/load_and_resilience.md), [AI harness](docs/ai_harness.md).

## Time saved
| Step | Before (min) | After (min) |
| --- | --- | --- |
| Find customer, job and ownership | 2 | 0 (code) |
| Job system, customs portal, permits | 5 | 0 (code) |
| Search emails, compare scanned documents, tracker | 11 | 0 (code) |
| Find procedure, decide payer | 3 | 0 (code) |
| Calculate D&D per container | 5 | 0 (code) |
| Write reply | 4 | 0.3 (local model, measured median 19 s) |
| Review draft, sources and evidence; edit; approve | – | 1.0 (person, measured: 4 tickets in 4 min 10 s) |
| **Total** | **30** | **1.3** |

Time saved: **28.7 minutes (96%)** per drafted question, with the "after" time measured on the prototype. Counting manual hand-overs (33% of sample messages, about 12 min each):
**25.2 minutes (84%)**. Even counting the overlapping per-ticket review windows (3.0 min), the saving is 89%. Assumptions and measurements: [docs/time_saved.md](docs/time_saved.md).

## Cost estimate
Local qwen3.5:4b, measured on 43 traced calls. A draft uses 600 tokens in / 101 out, and a chatbot answer 483 / 56.
Embeddings use about 18 tokens per query. Electricity: RM 0.4907/kWh (TNB, Sept 2026). The local cost is **RM 0.00014
per customer message** and **RM 0.00004 per chatbot question**, about **RM 0.007 a day** at 40 messages + 30 questions.
For comparison, the same tokens would cost RM 0.03 a day on Claude Haiku 5.5 or RM 0.62 a day on Claude Sonnet 5.5
(prices from platform.claude.com, 8 Dec 2026). See [docs/cost_estimate.md](docs/cost_estimate.md).

## Evaluation
Results on test sets built after the system:

| Measure | Result |
| --- | --- |
| Causes on labelled jobs | 38/38 |
| Made-up causes | 0 |
| Causes on unseen wording | 23/26, up from 0/26 before the meaning-match fix |
| D&D vs carrier invoices | 39/39 |
| Document mismatch recall (text and OCR) | 1.00 |
| OCR mismatch precision | 0.90 |
| Citations | 66/66 |
| Draft vs manual decision | 31/31 |
| Privacy leaks | 0 |

Eight failures were found and fixed, with before and after kept for each. See [docs/evaluation_report.md](docs/evaluation_report.md).

## Assumptions, risks and limits
- Assumptions (full list in `PROGRESS.md` → Decisions):
  - carrier = B/L prefix
  - D&D days = end − start, confirmed on 39 invoices
  - a hold runs from the first dated signal to the first resolving event
  - undated tracker remarks only corroborate
  - status-code wording for customers
  - reminder recipients when a draft is unassigned
- **Do not trust the answer when:**
  - the draft was handed to manual or shows NOT_ENOUGH_EVIDENCE, INFERRED_PERIOD, OVERLAPPING_CAUSES,
    CONFLICTING_REFERENCES or BILLING_DISCREPANCY flags
  - the evidence comes only from low-quality scans (`ocr_uncertain`)
  - the cause was found by "meaning match" only (shown as `[meaning match]` in the evidence)
  - the question is about a charge not in the exports, or a period after the data ends
- Risks:
  - the small local model can mistranslate (3 meaning errors were found by hand reading and fixed)
  - names unknown to the dictionary are caught only by patterns
  - one person wrote both the rules and the labels
  - test sets are small

## Improvement plan
**Prototype.**
1. Work through the document review queue (49 unlinked documents, `ocr_uncertain` mismatches) with operations staff, and add vault-token and audit-log purging to the retention job.
2. Have an operations executive label a fresh sample of jobs, so the cause evaluation is independent.
3. Add a bigger local model (or a second GPU) for Malay drafts. The 4B model needs fixed wording to avoid mistranslation.
4. Make the Telegram bot's first reply include a privacy notice.

**The company's way of working.** The tool can only find causes that someone wrote down. The biggest gain is
upstream:
- add a **hold-reason field** to the job system with a short code list taken from the SOP cause catalogue (DOC_MISMATCH,
  PERMIT_PENDING, …), with a start and end date, filled in when the status becomes `HLD`/`QRY`
- ask carriers and brokers to quote the job number and B/L in email subjects
- stop pasting customer contact details into the tracker, and keep them only in the party master

This gives better evidence with less personal data in free text.

**Plan.**
1. Month 1: hold-reason codes in the job system and a one-page guide for staff. Effort: low (configuration and
   training). Who changes: operations executives and supervisors. Risk: staff skipping the field. Mitigation: make it
   mandatory when the status is changed.
2. Month 2: pilot the assistant with two executives on real chats, with every reply reviewed, and measure the review
   time with `app.eval.timing`.
3. Month 3: retention jobs, DPO sign-off of the DPIA, a GPU workstation (the main cost; token cost is under RM 1 a
   month) and a TLS proxy.
4. Risks:
   - over-trust in drafts. Keep approval mandatory and sample edits on the dashboard.
   - Telegram policy changes. Email can be used as a fallback channel.

## AI assistance
Code, tests and documents were written with Claude Code (Anthropic) as a pair programmer. The project data was not
given to the assistant. Data was inspected as counts, shapes or masked text, and every privacy check ran locally.
One early OCR survey printed partly garbled text to the assistant before the OCR filter existed. Since then, inspection
has used masked and filtered output only (see `PROGRESS.md` → Decisions). All models used by the system itself run locally.

## License
MIT. See [LICENSE](LICENSE).
