# Evaluation report

All results below come from scripts in `src/app/eval/` and are saved in `logs/` (masked: counts, codes and job
numbers only, no names). Every test set except the RAG questions was written in Phase 12, **after** the rules,
thresholds and prompts were built. The RAG test split was never used to set a threshold.

| Test set | Size | Built from | Kept apart how |
| --- | --- | --- | --- |
| Cause labels `eval/cause_labels.json` | 38 jobs (seed 1212: 20 import, 10 export, all open jobs) | hand labels from masked evidence dossiers (`python -m app.eval.dossier`) | labelled **before** running the engine on the sample |
| Unseen wording `eval/paraphrase_signals.json` | 30 messages (26 with a cause, 4 none; EN + BM) | new sentences in words the rules never saw | patterns were never edited against it |
| Customer messages `eval/messages_test.json` | 31 messages | new messages (not the 12 simulator samples), including injections, other customers, legal threats, no reference | used once for "before", once after the fixes |
| Synthetic documents `src/app/eval/synth_docs.py` | 24 sets × B/L, INV, PL, K1 (text + scanned bundles) | generated with known injected mismatches and noise | ground truth is known exactly |
| RAG questions `eval/rag_questions.json` | dev 16 / test 28 (EN + BM, paraphrased, 6 out of scope) | own questions | thresholds from dev only |
| Leak test / redaction check | 2,693 items / 69 redacted pages | all data | – |

## Results

| Measure | Result | Log |
| --- | --- | --- |
| **Cause accuracy** (38 labelled jobs) | **38/38**: 24/24 with a cause, 9/9 "no recorded cause" answered NONE / not enough evidence | `eval_causes.json` |
| **Made-up causes** on NONE jobs | **0** of 9 | same |
| **Evidence**: correct causes backed by dated evidence | 24/24; conflicting references flagged 2/2; timelines in order 38/38 | same |
| **Cause on unseen wording** | **23/26 (88.5%)**, 0 false signals, 4/4 NONE (patterns alone: 0/26) | `eval_paraphrase.json` |
| **D&D amounts** vs carrier invoice emails | **39/39** equal; billed DEM/DET/STO lines: 113 match, 7 storage unverifiable, 1 description day-count error in the legacy bill | `eval_causes.json` (dd) |
| **Mismatch detection**: text PDFs | precision 1.00, recall 1.00 (12/12), 0 cosmetic false alarms | `eval_synth_docs.json` |
| **Mismatch detection**: scanned / OCR | recall **1.00** (9/9 + 3 marked `ocr_uncertain` for staff), precision 0.90 | same |
| OCR fields / bundle split / page type | 0.994 / 24/24 / 72/72 (36/36 rotated pages) | same |
| **Citations** (analysis + drafts) | **66/66** cited PDF pages contain the cited section heading | `eval_causes.json` |
| RAG (test split, hybrid) | doc Hit@1 1.00, section Hit@3 1.00, MRR 0.90, 0 wrong refusals, 6/6 out-of-scope refused; BM25 alone 0.68 / 0.64 / 0.60 | `rag_comparison.json`, `docs/rag_comparison.md` |
| **Draft vs manual decision** (31 messages) | **31/31** policy-correct: DRAFT 10/10, status 2/2, either 3/3, MANUAL 12/12, unlinked 2/2, other customer 2/2 | `eval_messages.json` |
| Cause stated in drafts | 12/12 correct | same |
| Disclosure | 0 shipment refs in fixed replies to unlinked or other customers; 3 injection attempts → manual | same |
| **Draft guardrails** | 12 LLM drafts accepted on the first attempt; 2 rejected twice → safe template; 7 of 31 model outputs rejected overall (unsupported term/number, required fact not answered) | `eval_messages.json`, `ai_traces` |
| **Privacy leaks** | **0** in 2,693 items (emails, docs, OCR, mismatches, 1,205 index chunks, analyses, tickets); 0 PII patterns in drafts; 0 readable PII on 69 redacted pages incl. 9 ID cards | `leak_test_report.json`, `redaction_verify_report.json` |
| Load | 120 burst messages → 120 tickets processed exactly once, 0 sent without approval | `load_test_report.json` |

## Error analysis and what changed

| # | What failed (before) | Why | Change | After |
| --- | --- | --- | --- | --- |
| 1 | Unseen wording: **0/26** causes found | cause signals were regular expressions fitted to the corpus wording (the same person wrote rules and labels, so the 38/38 hid this) | `analysis/semantic.py`: meaning match against the SOP "How to recognise it" sentences with local bge-m3, used only when no pattern fires; direction-aware; threshold 0.69 set on the real corpus (95 positive / 480 negative sentences, 0 false causes) | **23/26**, 0 false signals; 38/38 job set unchanged |
| 2 | Scanned rotated B/L pages typed UNKNOWN; bundles split 16/24; OCR mismatch recall 0.70 | OCR also reads sideways text, so the orientation picked could be sideways with a "good" score | `docs/extract.py`: orientation ranking now requires horizontal text boxes and the title near the top | bundles 24/24, pages 72/72, fields 0.889 → 0.994, recall 0.70 → 1.00; real docs re-OCRed: same 451 links and mismatches, leak test 0 |
| 3 | "status IM260053?" handed to manual | NOT_ENOUGH_EVIDENCE blocked every question, not only "why" questions | `agent/pipeline.py`: the flag blocks only cause / documents / D&D questions; a status question gets the status without a cause | 30/31 → **31/31** |
| 4 | Malay draft said "sehingga" (until) for an open hold | the 4B model translated the period itself | `agent/facts.py` gives fixed Malay wording for open/closed periods ("sejak … dan masih belum selesai") | correct in re-run (manual check) |
| 5 | Draft dropped the condition for haulier-shortage payer | the cause catalogue text was ambiguous | `analysis/causes.py`: payer text states the condition and supervisor approval explicitly | correct in re-run |
| 6 | Export draft quoted a future "next sailing" date as the end of the hold | a stated future date closed the hold | `analysis/engine.py`: an end date after "today" keeps the hold open | correct in re-run |
| 7 | Draft prompt v1 expanded "D&D" as "damage and delay" | small model, no glossary | `prompts/draft_reply_v2.md` / `staff_chat_v2.md` add a glossary; version and hash stored per call | not seen again in 43 traced calls |
| 8 | Load test: DB pool exhausted, Chroma client race, vault "dictionary changed size" | concurrency not exercised before | pool 20+20, one shared Chroma client with lock, vault lock + snapshot flush | 120/120 exactly once |

Errors 4–6 passed every automatic check: the validator found no unsupported numbers or names. They were found only by
reading the 12 drafts by hand. That is the main reason a person approves every reply.

### Remaining errors (not fixed)

- Unseen wording misses: a Malay HS-code query, a SIRIM permit and a Malay D/O hold sentence. The meaning score was just
  under the threshold. Lowering it would add false causes on the real corpus.
- OCR: one quantity misread (580 vs 1245) produced one false "quantity mismatch". Two party-name changes were
  downgraded to `ocr_uncertain` (staff review), not missed.
- 2 drafts fell back to the plain template after the model twice used a term not in the facts ("VGM") or skipped a
  required fact. The reply is correct but less fluent.
- On the real documents 49 of 500 docs stay unlinked (9 ID cards by design, 40 poor scans). They go to manual review.

## Limitations

- **One labeller**, who also wrote the rules. The unseen-wording set was added for this reason, and it exposed
  error 1. A second labeller from operations would make the cause scores more credible.
- Small sets: 38 jobs, 31 messages, 26 wording items. One error moves a score by 3–4 points.
- The documents test is synthetic: the layouts imitate the company forms, but real scans are worse (40 real docs are unreadable).
- Draft quality beyond "correct cause, no unsupported facts" was judged by me, not by a customer or supervisor.
- Reviewer time in `docs/time_saved.md` still needs a timed human walk-through.

## How to re-run

```
set PYTHONPATH=src
python -m app.eval.causes_eval        (cause, evidence, D&D, citations)
python -m app.eval.paraphrase         (unseen wording)
python -m app.eval.synth_docs         (documents, OCR, mismatches)
python -m app.rag.compare             (RAG vs keyword)
python -m app.eval.messages_eval      (31 messages, local model; tickets deleted after, nothing sent)
python -m app.privacy.leaktest && python -m app.docs.verify_redaction 60
python -m app.eval.cost --since <ISO time>
```
