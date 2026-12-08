# Design document: Freight Hold Assistant

## 1. Users and who answers whom

| Who | Asks / does | Through |
| --- | --- | --- |
| Customer (importer / exporter contact) | "Why is my container held?", "Why was I charged D&D?" | Telegram bot |
| Operations executive | reviews drafts, checks evidence, approves / edits / rejects, writes manual replies, asks the chatbot | Staff UI (Streamlit) |
| Supervisor | everything an executive does + reassigns, sees overdue drafts, approval history, dashboard | Staff UI |
| Admin | users and roles, Telegram chat ↔ customer links, procedure uploads, audit log. **No** shipment evidence, case files or approvals | Staff UI |
| Sales staff | ask the operations team or use the staff chatbot (read-only) | Staff UI |

## 2. Flow: one customer message

1. **Intake** (code): a Telegram update becomes exactly one ticket (`update_id` unique, offset saved in the same
   transaction). The text is masked at once. Attachments are never downloaded.
2. **Identity** (code): the chat must be linked by an admin to a customer (party). If it isn't linked, a fixed POL-02 reply goes out, still approved by staff.
   A reference that belongs to another customer gets the same "not found under your account" reply as an unknown one.
3. **Policy triggers** (code): injection attempts, personal-data requests, legal threats, money complaints, no reference
   → **manual**, with the reason.
4. **Analysis** (code): evidence from job system exports, SE16 tables, tracker, linked emails and OCRed documents →
   timeline → holds → primary cause from the SOP catalogue → payer (POL-01) → D&D per container (TAR-01).
   Weak, inferred, conflicting or overlapping evidence, unexplained D&D days or a billing mismatch → **manual**.
5. **Draft** (AI, local): numbered masked facts → `qwen3.5:4b` → JSON reply citing fact ids → validator
   (schema, cited facts exist, required facts answered, no numbers/names/refs outside facts, no promises, no PII
   patterns) → one retry → plain template.
6. **Review** (person): the executive sees the draft with re-identified names, sources (procedure page links),
   evidence and timeline. They approve as is, edit (the diff is stored), reject, or reply manually.
7. **Send** (code): the outbox re-checks the approval and the chat link, then sends once (at most once).
8. **Reminders** (code): a draft waiting longer than `REVIEW_REMINDER_MINUTES` (120) → one email per ticket, kept
   in Postgres so it survives restarts.

## 3. Architecture and data flow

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

New in this project: everything inside the privacy boundary. The company today has only the source files and the
coded status (`HLD`, `QRY`) in the job system.

## 4. How the sources are linked

- **Keys:** job number (`IM26xxxx` / `EX26xxxx`), B/L number (carrier prefix + digits) and container number
  (ISO 6346, check digit verified) are normalised in `ingest/normalize.py` and found again in emails, tracker,
  documents and messages.
- Emails are linked through every reference they contain. If the references point to two jobs, the email is flagged
  `conflict` and is **not** used as evidence. Unknown job numbers are never guessed.
- Documents are linked by job no., B/L, form/permit no., invoice → packing list and containers, in priority order,
  with a conflict flag. 49 of 500 stay unlinked → manual.
- Customer → party: full name from the tracker, else a unique prefix match on the truncated job-list name.
- Telegram chat → party: admin-maintained link (import from `telegram_contacts.csv`). Ownership = chat's party =
  job's party.
- Assumptions are listed in `PROGRESS.md` → Decisions (e.g. carrier = B/L prefix, D&D days = end − start,
  hold = first dated signal → first resolving event, status-code wording).

## 5. AI vs plain code vs person

| Task | Done by | Why |
| --- | --- | --- |
| Parsing, linking, D&D arithmetic, free time, tariff tiers, POL-01 split | **code** | must be exact and repeatable; LLM arithmetic is unreliable |
| Cause from evidence | **code** (patterns + SOP catalogue), with a **local embedding** meaning match as fallback | causes must be traceable to evidence and a procedure; never invented |
| Draft vs manual decision, ownership, disclosure | **code** | safety rules must not depend on a model |
| OCR and mismatch detection | **code** (local OCR model + rules) | documents contain personal data and stay local |
| Procedure / case search | **AI embeddings + BM25** | paraphrased and Malay questions; keyword-only scored 0.68 vs 1.00 |
| Writing the reply in the customer's language | **AI** (local LLM) | fluent bilingual text; constrained to numbered facts and validated |
| Staff chatbot answers | **AI** + validated citations, extractive fallback | |
| Approving, editing, rejecting, manual cases, re-identifying names | **person** | POL-02: nothing reaches a customer without approval; accountability |

## 6. What is automated and what is human

Automated: intake, identity check, analysis, D&D, draft, validation, reminders, sending **after** approval, audit.
Human: every customer reply's approval, all manual hand-overs, Telegram link registration, user management,
procedure uploads, decisions on overlapping causes, disputes and refunds.
