# Privacy Design Note and DPIA

Teaching exercise, not legal advice. Sources checked on 8 Dec 2026 are listed in §12.

**Design principle: no personal data leaves the company machine for any AI step.** Embeddings (bge-m3), drafting
and the chatbot (qwen3.5:4b) and OCR (RapidOCR) all run locally. The models also receive masked text only, so a
future switch to a cloud model would not by itself expose names.

## 1. Personal data map

| Source | Personal data found | Handling |
| --- | --- | --- |
| `LEGACY_*` job list, SE16 tables | customer (company or sole-proprietor) names, truncated | customer names → `[ORG_…]` tokens |
| Party master | names, NRIC, phone, address, registration no., contact persons | allow-list: NRIC, phone, address, reg. no. and contacts **never leave the DB**. Name → token |
| `Ops_Tracker.xlsx` | PIC names, customer contacts, free-text remarks with names | PIC → `[PERSON_…]`; remarks masked |
| Emails (575) | sender/recipient names and addresses, signatures, phone numbers, greetings ("Dear Encik …"), names in body | masker: dictionary + regex (email, phone, NRIC, passport, bin/binti, greetings, signatures, labelled names); external domains → token |
| Text PDFs | consignee/shipper contacts, signatory names, addresses | same masker on extracted text |
| Scanned PDFs / images | names, addresses, **signatures, handwriting, ID card copies** (9) | local OCR → fuzzy masking → **default-deny filter** (unknown words → `[UNREADABLE]`); ID cards detected → text withheld, fields empty, page fully blacked; redacted PNGs for staff screens |
| Procedures | staff roles only | indexed after masking |
| Closed cases | customer and handler in headers, names in text | headers not indexed; text masked; PDFs only behind sign-in |
| Telegram messages, `telegram_contacts.csv` | chat id, contact names, whatever customers type | text masked on intake; raw text kept locally for staff only |

## 2. Privacy gateway: what the model sees

| Data type | Method (code) | Shown working |
| --- | --- | --- |
| Structured fields | `privacy/records.py` allow-list per table (KEEP / TEXT / TOKEN / DOMAIN / DROP); unlisted fields and tables refused | leak test, `tests/test_privacy.py` |
| Free text (emails, remarks, messages) | `privacy/masker.py`: dictionary of known people/orgs with name variants + regex detectors | 575 emails, 0 leaks |
| OCR output | fuzzy matching for OCR spelling errors, then the default-deny filter | 221 OCR pages, 0 leaks |
| Images | `docs/redact.py`: PII lines, unreadable lines, signature areas and handwriting boxed; ID cards blacked; `verify_redaction.py` re-OCRs the result | 69 pages incl. 9 ID cards: **0 readable PII** |
| Customer messages | masked on intake; only `text_masked` is passed on | 31-message eval: 0 PII patterns in drafts |

Tokens are `[TYPE_<10 hex HMAC>]`, the same for the same value, so the model can still tell people apart. Originals are
Fernet-encrypted in `pii_vault`, with keys in `.env`.

## 3. What the AI must never see, and the proof

Never sent to a model: identity numbers, ID card images or any page image, phone numbers, email addresses, home or
office addresses, bank account numbers, vehicle plates, signatures, customer or staff names (tokens only), raw
emails, attachments.

Proof:
- **Leak test** `python -m app.privacy.leaktest` scans every place model input is built from: parties, jobs,
  tracker, 575 emails, 500 documents (text + OCR), mismatch values, all 1,205 vector-index chunks, 100 analyses and
  tickets. It checks exact values, name parts, patterns and compacted names. Result: **2,693 items, 0 leaks**
  (`logs/leak_test_report.json`, counts and locations only).
- The AI never receives images. Only `documents.masked_text` is used, by construction.
- Draft validator rejects any email / phone / NRIC pattern before a draft is stored.
- `ai_traces` stores the prompt version, a hash of the input, token counts and outcomes, never the text.

## 4. Data minimisation

- The drafting model gets about 600 tokens of **numbered facts** (status, cause, payer, open documents, D&D
  figures) for the one job asked about, not the emails or documents behind them.
- The chatbot gets the top masked procedure sections only. Cases are shown to staff as history and are not sent to
  the model with names.
- Admins cannot read shipment evidence or case files. Logs keep ids and counts (KB queries: length only; chatbot
  questions are not logged).

## 5. Cross-border transfer

| Flow | Leaves Malaysia? | What | Basis and safeguards |
| --- | --- | --- | --- |
| Embeddings, LLM, OCR | **No** | – | local Ollama / ONNX |
| Telegram | **Yes**: Telegram is an overseas service, and its servers are outside Malaysia | the customer's own message, and the **approved** reply to a verified, linked chat | the customer chose to contact the company on Telegram, and the reply is needed to answer their contract-related question (s129 conditions as amended in 2024, PDPC Cross-Border Guideline 2025). Safeguards: only the linked customer's own shipment; no ID numbers, contacts or other parties; no documents or attachments; human approval; a privacy notice in the first reply each chat receives (built; the reviewer approves it with the draft) |
| Reminder emails | local SMTP | ticket number + link only | no customer data |

**Transfer impact assessment (short).** The data is low sensitivity (shipment status, cause, charges of the customer's
own job). The volume is low (≈40 messages a day). The recipient (Telegram) is not under Malaysian law, and messages are not
end-to-end encrypted in bot chats. The main risk is exposure of business information at Telegram. Mitigations:
minimum content, no identity data, chats verified by an admin, customers can use email instead. Residual risk:
**low**, accepted, with a record of the transfer kept (the tickets table).

## 6. Re-identification

Staff with the `reidentify` permission (ops, supervisor, admin) see real names through `/api/reidentify`. It
decrypts tokens in the API, never in the model. Every use is audited (count and types, never values). **ID numbers are never
re-identified.** The outbox re-identifies only PERSON/ORG tokens in the **approved** reply, just before sending.

## 7. Search index

Chunks are masked before embedding. Case headers (customer, handler) are excluded. Superseded procedures are stored
with their status and filtered out of every query. The leak test scans all 1,205 index documents. The ChromaDB folder
is git-ignored and never published.

## 8. Logs, retention and deletion

| Store | Contains personal data? | Retention (proposal; to be confirmed by the company's DPO) | Status |
| --- | --- | --- | --- |
| Source exports, emails, PDFs | yes | company's existing records policy | not ours to change |
| `tickets.text_raw` | yes (customer text) | 12 months after the ticket is finished (Sent / Rejected / Closed), then masked text only | **built**: `app.privacy.retention`, daily in the worker, `RETENTION_RAW_TEXT_DAYS` |
| `pii_vault` | yes (encrypted) | delete tokens no longer referenced, yearly | **designed** |
| `ai_traces`, app logs | no (hashes, counts) | 12 months | **built** (`RETENTION_TRACE_DAYS`) |
| `audit_log` | ids and usernames only | 7 years (append-only, hash-chained) | built (append-only); purge designed |
| Redacted images, index | masked | rebuilt on demand | built |

Deletion request from a data subject: remove their dictionary entries and vault tokens. Rebuilding the index and
re-masking then keeps only unlinked tokens. Their tickets' raw text is replaced by the masked text (the retention job does this for every finished ticket after 12 months).

## 9. Access control

Sign-in with scrypt passwords, lockout and 8 h opaque sessions. Server-side role map on every endpoint (`auth/security.py`).
Signed, expiring links for PDFs. Postgres and Redis bind to 127.0.0.1. Details are in `docs/security.md`.

## 10. Breach response (short)

1. **Contain** (hour 0): revoke sessions (disable users), rotate the bot token and `.env` keys, stop the worker.
2. **Assess** (within 24 h): use the audit log hash chain (`verify_chain`) and the access entries to find what was read
   and by whom, and which customers are affected.
3. **Notify:** if significant harm is likely or the breach is of significant scale, notify the PDP Commissioner
   **within 72 hours** of discovery and affected individuals **within 7 days** of that notice (PDPA s12B, DBN Guideline 2025).
4. **Record:** keep the breach register for at least 2 years. Fix the cause and re-run the leak test.

## 11. DPIA (short)

| Risk | Likelihood | Impact | Controls | Residual |
| --- | --- | --- | --- | --- |
| Shipment details sent to the wrong customer | low | high | admin-verified chat links, ownership check, identical reply for "not yours" and "unknown", disclosure guard, human approval | low |
| Personal data reaching an AI model | low | high | local models, masking + default-deny OCR, leak test 0 | low |
| Unapproved reply sent | very low | high | only the outbox sends; DB CHECK requires an approver; at-most-once | very low |
| Made-up cause or citation in a reply | medium (small model) | medium | facts-only prompt, validator, NOT_ENOUGH_EVIDENCE → manual, reviewer | low |
| Prompt injection via messages, emails or documents | medium | medium | inputs treated as data, injection → manual, model has no tools or actions | low |
| Staff misuse of re-identification | low | medium | role check, audited, no ID numbers | low |
| Raw text kept too long | low | low | retention job (12 months), audited | low |
| Telegram as an overseas processor | certain | low | minimum content, TIA above | low |
| Unknown names missed by the masker (not in the dictionary) | medium | medium | patterns, greetings and signatures; local-only models limit the impact | low |

Decision: proceed. Human review stays mandatory for all customer replies.

## 12. Sources (checked 8 Dec 2026)

- Personal Data Protection Act 2010 (Act 709) and Personal Data Protection (Amendment) Act 2024 (Act A1727), in force in
  phases from 1 Jan 2025 (cross-border and processor security 1 Apr 2025; DPO and breach notification 1 Jun 2025):
  https://insightplus.bakermckenzie.com/bm/data-technology/malaysia-personal-data-protection-amendment-act-2024-to-come-into-force ,
  https://www.dfdl.com/insights/legal-and-tax-updates/malaysia-implementation-of-the-personal-data-protection-amendment-act-2024/
- PDPC Guideline on Data Breach Notification and Guideline on Appointment of DPO (Feb 2025, in force 1 Jun 2025):
  https://privacymatters.dlapiper.com/2025/03/malaysia-guidelines-issued-on-data-breach-notification-and-data-protection-officer-appointment/ ,
  https://cms.law/en/sgp/legal-updates/new-guidelines-on-mandatory-breach-notifications-under-malaysia-s-personal-data-protection-act-2010
- Personal Data Protection Guideline on Cross-Border Personal Data Transfer (29 Apr 2025):
  https://www.mayerbrown.com/en/insights/publications/2025/07/from-legislative-reform-to-practical-guidance-key-amendments-to-malaysias-pdpa-and-the-launch-of-cross-border-transfer-guidelines ,
  https://insightplus.bakermckenzie.com/bm/data-technology/malaysia-cross-border-personal-data-transfer-guideline
- Primary texts: Department of Personal Data Protection, https://www.pdp.gov.my
