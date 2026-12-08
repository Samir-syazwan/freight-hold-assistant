# Cost estimate per run

Measured on 8 Dec 2026 with `PYTHONPATH=src python -m app.eval.cost --since 2026-12-08T07:00 --chat 12`
→ `logs/cost_measured.json`. Token counts come from the `ai_traces` table (Ollama's `prompt_eval_count` /
`eval_count` for every model call), not from guesses.

## 1. What runs, and where

| Step | Model | Where | Runs per |
| --- | --- | --- | --- |
| Customer reply draft | `qwen3.5:4b` (Ollama) | local GPU (RTX 2050, 4 GB) | drafted ticket (1 call + at most 1 retry) |
| Staff chatbot procedure answer | `qwen3.5:4b` | local | chatbot procedure question |
| Query / message embedding | `bge-m3` (Ollama) | local | KB search, chatbot question |
| Index build | `bge-m3` | local | once per procedure upload (1,205 chunks) |
| Cause, timeline, holds, D&D, mismatches, decisions | none (Python) | local | every message — **no tokens** |

Unlinked senders, other customers' references, POL-02 manual triggers and weak evidence are decided by code
**before** any model call, so those messages cost nothing.

## 2. Measured tokens

| Call type | Calls measured | Tokens in (mean) | Tokens out (mean) | Seconds (mean) |
| --- | --- | --- | --- | --- |
| Draft (`draft_reply_v2`) | 31 (27 tickets) | 600 | 101 | 14.6 |
| Chatbot (`staff_chat_v2`) | 12 | 483 | 56 | 5.4 |
| Embedding per query (`bge-m3`) | 12 | 18 | – | <0.1 |
| Index build (all masked chunks) | once | ≈43,300 (chars ÷ 4) | – | 35 s |

Draft calls per drafted ticket: **1.15** (the validator rejected 7 of 31 outputs; a rejected first attempt gets one retry with feedback, then the template).

## 3. Prices (source and date)

| Item | Price | Source (checked 8 Dec 2026) |
| --- | --- | --- |
| Local model | electricity only: 60 W × run time (assumed laptop draw under GPU load) | – |
| Electricity | **RM 0.4907 / kWh** = TNB average base tariff 45.40 sen (RP4, from 1 Jul 2025) + AFA 3.67 sen (Sept 2026) | tnb.com.my tariff & AFA announcements |
| Claude Haiku 5.5 (comparison) | USD 0.10 in / 0.50 out per 1M tokens | https://platform.claude.com/docs/en/about-claude/pricing |
| Claude Sonnet 5.5 (comparison) | USD 2.00 in / 10.00 out per 1M tokens | same |
| OpenAI gpt-5-mini (comparison) | USD 0.25 in / 2.00 out per 1M tokens | https://openai.com/api/pricing/ |
| USD → MYR | **4.20** (assumption; the 2026 rates in the legacy charge report range 4.16–4.24) | `exports/LEGACY_CHARGES` |

The cloud prices are listed **only for comparison**. The design sends no customer text to a cloud model (see
`docs/privacy.md`). Using one would need a transfer impact assessment first.

## 4. Cost per question and per customer message

| | Local (as built) | Haiku 5.5 | gpt-5-mini | Sonnet 5.5 |
| --- | --- | --- | --- | --- |
| One draft call | RM 0.00012 | RM 0.00046 | RM 0.00148 | RM 0.0093 |
| **Per customer message** (1.15 draft calls + local embedding) | **RM 0.00014** | RM 0.00053 | RM 0.0017 | RM 0.0107 |
| **Per chatbot question** (1 call + local embedding) | **RM 0.00004** | RM 0.00032 | RM 0.00098 | RM 0.0064 |

The per-message figure assumes every message is drafted, which is an upper bound. In the held-out test 14 of 31 messages
were drafted. The rest were fixed replies or manual hand-overs and needed no model call.

## 5. Per day at the expected volume

**Volume assumption.** The exports hold 100 jobs and 575 operational emails over 173 days (1 Jun – 20 Nov 2026), about
3.3 emails a day. With roughly 15–20 jobs open at a time and the customer asking at most about once a day per
open job, that gives under 20 questions a day. I plan for **40 customer messages and 30 staff chatbot
questions a day**, about twice that, plus a growth case of five times that.

| Scenario | Local (as built) | Haiku 5.5 | gpt-5-mini | Sonnet 5.5 |
| --- | --- | --- | --- | --- |
| 40 messages + 30 questions / day | **RM 0.007** | RM 0.03 | RM 0.10 | RM 0.62 |
| Same, per month (22 working days) | RM 0.15 | RM 0.68 | RM 2.14 | RM 13.62 |
| Growth: 200 messages + 150 questions / day | RM 0.03 | RM 0.16 | RM 0.49 | RM 3.10 |

For the local design the real cost is not tokens. It is the machine: a GPU PC that is always on, plus staff time to keep it running.
The token cost is far below RM 1 a month at any of these volumes. Index rebuilds (≈43k embedding tokens) happen only when a
procedure is uploaded, and the local cost is negligible.

### Check: estimate vs measured

Before measuring, I estimated tokens from prompt and text lengths (≈4 characters per token): draft 528 in / 73 out,
chat 592 in / 60 out. Priced at Haiku 5.5, the estimate is **19% below** the measured draft cost and **17% above**
the measured chat cost. At gpt-5-mini it is 21% below and 15% above. All are within about 20%, so the measured
figures above are the ones to use. The estimate ran low because the facts blocks and the JSON keys were longer
than planned.

## 6. How cost is kept down (and could go lower)

1. **Rules first:** code answers or routes most messages without a model (fixed replies, ownership checks, POL-02 triggers,
   weak evidence → manual). 17 of 31 test messages used no model call.
2. **Small, fact-only prompts:** the model gets numbered masked facts (≈600 tokens), not emails or documents.
3. **Bounded output:** a JSON schema and a short-reply instruction give about 100 output tokens.
4. **At most one retry**, then a deterministic template. A bad model cannot loop and burn tokens.
5. **Caching:** analyses, KB results and query embeddings are cached in Redis and cleared when their version changes.
   A repeated chatbot question costs no model call.
6. **Rate limits:** 5 AI drafts per chat per 10 minutes. Extra messages go to a person, which caps abuse cost.
7. **Model kept loaded** (`keep_alive`): a cold load cost 33 s on the first call. Warm calls take 3–15 s.
8. Possible next steps: share one model for drafting and chat to avoid model swaps on the 4 GB GPU; batch the
   overnight index rebuilds; skip the retry when the only validation error is a missing optional fact.
