# Time saved: one "why is my container held / why was I charged D&D?" question

## Before (today's process, from the brief)

An operations executive answers each chat by opening the job system, customs portal, permit status, shipping-line
emails, scanned documents and the Excel tracker one by one, then answers from memory of the procedures (assignment brief §3).

| Step | Before (min) | After (min) | After: how it is done |
| --- | --- | --- | --- |
| 1. Read the message, find the customer and the job (from B/L, container or job no.), check it is their shipment | 2 | 0 | code: intake + reference matching + ownership check (automatic) |
| 2. Job system: status, ETA, discharge, gate dates, containers | 2 | 0 | code: analysis engine (automatic) |
| 3. Customs portal and permit status | 3 | 0 | code: SE16 customs/permit fields in the timeline |
| 4. Search the mailbox for carrier, broker and customer emails about the job | 5 | 0 | code: linked emails, cause signals, conflicting-reference check |
| 5. Open scanned B/L, invoice, packing list and K1 and compare them | 4 | 0 | code: OCR, field extraction, mismatch detection |
| 6. Excel tracker remarks | 2 | 0 | code: tracker remarks as corroboration |
| 7. Find the procedure and decide who pays | 3 | 0 | code: cause catalogue (SOPs, POL-01) with citation |
| 8. Work out D&D days and amounts per container from the tariff | 5 | 0 | code: D&D calculator (TAR-01, POL-01 split) |
| 9. Write the reply | 4 | 0.3 | AI: local model drafts from masked facts (**measured**: message → draft ready, median 19 s) |
| 10–12. Reviewer opens the ticket, reads the draft, sources and evidence, edits if needed, approves; reply is sent | – | 1.0 | person (**measured**: 4 tickets reviewed in 4 min 10 s) + code (send measured median 1.3 s) |
| **Total** | **30** | **1.3** | |

**Time saved: 28.7 minutes per drafted question (96%).**

When the case is handed to a person (weak or conflicting evidence, money complaint, no reference), the
executive still starts from the analysis screen, not from six systems. I estimate 12 minutes instead of 30
(steps 1–8 are already done; the person checks the evidence and writes the reply). In the sample messages 4 of 12
were manual (33%). Weighted: 0.67 × 1.3 + 0.33 × 12 = **4.8 minutes → 25.2 minutes saved (84%)**.

## What was measured on the prototype

Timed review session on 8 Dec 2026: 4 customer messages (IM260097, IM260096 in Malay, IM260090, EX260068) were sent
through the Telegram simulator; the worker drafted all 4 with the local model; the reviewer signed in as `ops1`,
opened each ticket, checked the draft and sources and approved it. Measured from the audit log and ticket
timestamps with `python -m app.eval.timing --since 2026-12-08T08:10` → `logs/timing_measured.json`.

| Measure | Value | Source |
| --- | --- | --- |
| Message → draft ready (intake, ownership, analysis, LLM, validation) | median **18.7 s** (13–28 s, 4 tickets) | `logs/timing_measured.json` |
| Reviewer: first ticket opened → last approval | **4 min 10 s for 4 tickets = 1.04 min per ticket** | audit log (`ticket.view` 08:32:06 → `ticket.approve` 08:36:16) |
| Approved → delivered to the customer chat | median **1.3 s** | `logs/timing_measured.json` |
| Message → validated draft, held-out test (12 LLM drafts) | median 13.3 s, max 42.4 s | `logs/eval_messages.json` |
| Message → manual hand-over / fixed reply | median 0.3 s | same |
| Ticket list / analysis / KB search response (20 staff at once) | p50 238 / 358 / 345 ms | `logs/load_test_report.json` |

Why the session total and not the per-ticket figure: `app.eval.timing` also reports each ticket's "first view →
approval" window (2.0–3.5 min, median 3.0 min). The reviewer opened all four tickets first and approved them
afterwards, so those windows overlap and count the same minutes several times. Dividing the whole session by the
number of tickets counts each minute once. **Upper bound:** even with the overlapping 3.0 min per ticket, the
total would be 3.3 min and the saving 26.7 min (89%).

Limits: 4 tickets, one reviewer who knows the system well (a new executive would be slower at first), no draft
needed editing. The earlier 3 approvals made by test scripts (0.1 s) are excluded.

## Assumptions

- "Before" minutes are my estimate from the brief's description (six systems opened one by one). The company gave
  no measured baseline. A typical case is one job with 1–3 containers. Searching emails and calculating D&D
  dominate.
- D&D questions include step 8. A pure "why held?" question saves about 5 minutes less (before ≈ 25 min).
- The reviewer does read the sources and evidence (POL-02 s2.2). Skipping that would be faster but unsafe, so the
  time is counted.
- Customer waiting time also drops: from "when the executive is free" to message → draft in about 20 s plus the
  review queue. Reminder emails after `REVIEW_REMINDER_MINUTES` (120) cap how long a draft waits unseen.
