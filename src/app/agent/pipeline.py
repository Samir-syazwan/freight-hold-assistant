"""Ticket pipeline: New ticket -> 'Pending review' with a draft + sources, or
'Manual reply needed' with the reason and no draft. Nothing here sends anything.

Order of checks (each one can stop the pipeline):
 1. sender not linked to a customer       -> fixed verification reply (POL-02 s1.2), no AI
 2. POL-02 s5.1 triggers (injection, personal-data request, legal threat, money complaint)
                                           -> manual
 3. no / unclear shipment reference        -> manual
 4. reference not owned by this customer   -> fixed "not found under your account" reply (no disclosure)
 5. evidence insufficient for the question -> manual (with the analysis flags as reason)
 6. facts -> local LLM draft -> guardrails -> (retry once) -> deterministic fallback
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as M
from app.agent import templates
from app.agent.facts import build_facts, similar_cases
from app.agent.intents import classify, language, manual_triggers
from app.agent.llm import LLMError, draft
from app.agent.trace import update as trace_update
from app.agent.validate import validate
from app.analysis.engine import analyze_job, resolve_jobs
from app.auth.security import now
from app.ingest.normalize import find_refs
from app.privacy.masker import Masker
from app.rag.embed import EmbeddingError
from app.rag.search import search_kb

log = logging.getLogger("agent")
WEAK = {"weak", "inferred"}


def _set(db: Session, t: M.Ticket, status: str, event: str, details: dict) -> None:
    db.add(M.TicketEvent(ticket_id=t.id, ts=now(), event=event, from_status=t.status, to_status=status, details=details))
    t.status = status
    t.updated_at = now()
    if status == "Pending review":
        t.pending_since = now()
        _add_privacy_notice(db, t)


def _add_privacy_notice(db: Session, t: M.Ticket) -> None:
    """First reply to a chat carries the Telegram privacy notice. It is part of the draft, so the
    reviewer sees and approves it like any other text."""
    if not t.draft_text:
        return
    replied = db.scalar(select(M.Ticket.id).where(M.Ticket.chat_id == t.chat_id, M.Ticket.id != t.id,
                                                  M.Ticket.sent_at.isnot(None)).limit(1))
    if replied is None:
        notice = templates.PRIVACY_NOTICE[language(t.text_raw)]
        if notice not in t.draft_text:
            t.draft_text = t.draft_text + "\n\n" + notice


def _manual(db: Session, t: M.Ticket, reason: str, code: str) -> str:
    t.manual_reason = reason
    t.draft_text = None
    _set(db, t, "Manual reply needed", "manual", {"reason_code": code})
    return "Manual reply needed"


def _fixed(db: Session, t: M.Ticket, text: str, code: str, source: dict) -> str:
    t.draft_text = text
    t.draft_sources = [{"id": "P1", "text": "Policy reply", "source": source}]
    t.draft_meta = {"kind": "fixed_template", "template": code}
    _set(db, t, "Pending review", "drafted", {"kind": "fixed_template", "template": code})
    return "Pending review"


def process_ticket(db: Session, t: M.Ticket, masker: Masker) -> str:
    if t.status != "New":
        return t.status
    lang = language(t.text_raw)
    intents = classify(t.text_raw)
    t.intent = ",".join(intents)
    pol_verify = {"type": "procedure", "doc_code": "POL-02", "section": "1"}

    # 1. identity
    if not t.linked:
        return _fixed(db, t, templates.UNLINKED[lang], "unlinked_sender", pol_verify)

    # 2. messages that need a person
    trig = manual_triggers(t.text_raw)
    t.injection_flag = "prompt_injection" in trig
    if trig:
        return _manual(db, t, "Needs a person under POL-02 s5.1: " + ", ".join(trig).replace("_", " "), trig[0])
    if t.context.get("attachment"):
        return _manual(db, t, "Customer sent an attachment; attachments are not opened automatically.", "attachment")

    # Load protection: many messages from one chat in a short time are kept (never dropped)
    # but handed to a person instead of triggering more model calls.
    from app.config import get_settings
    from app.infra.kv import allow
    if not allow(f"draft:{t.chat_id}", get_settings().rate_drafts_per_chat_per_10min, 600):
        return _manual(db, t, "Many messages from this chat in a short time; not drafted automatically (rate limit).",
                       "rate_limited")

    # 3/4. shipment reference and ownership
    refs = find_refs(t.text_raw)
    cand = sorted({j for kind in ("job", "bl", "container") for v in refs[kind] for j in resolve_jobs(db, v)})
    if not any(refs.values()):
        return _manual(db, t, "No job, B/L or container number in the message (unclear shipment reference, POL-02 s5.1).",
                       "no_reference")
    owned = [j for j in cand if (job := db.get(M.Job, j)) and job.party_id == t.party_id]
    if not owned:
        return _fixed(db, t, templates.NOT_FOUND[lang], "reference_not_owned", pol_verify)
    if len(owned) > 1:
        return _manual(db, t, f"Message refers to several of the customer's shipments: {', '.join(owned)}.", "several_jobs")
    t.job_no = owned[0]

    # 5. evidence
    a = analyze_job(db, t.job_no, masker)
    flags = [f.split(":")[0] for f in a["flags"]]
    blocking = []
    if a["primary_cause"] is None and ("hold_reason" in intents or "documents_needed" in intents or "dd_charges" in intents):
        blocking.append("no recorded cause for this shipment")
    cause_question = bool({"hold_reason", "documents_needed", "dd_charges"} & set(intents))
    if "NOT_ENOUGH_EVIDENCE" in flags and cause_question:
        blocking.append("not enough evidence (analysis)")
    if a["primary_cause"]:
        h = next(h for h in a["holds"] if h["cause"] == a["primary_cause"]["code"])
        if h["strength"] in WEAK:
            blocking.append(f"evidence for the cause is {h['strength']}")
    if "dd_charges" in intents:
        if "OVERLAPPING_CAUSES" in flags:
            blocking.append("overlapping causes - supervisor decides the D&D split (POL-01)")
        if a["dd"]["unattributed"] and a["dd"]["unattributed"]["days"]:
            blocking.append(f"{a['dd']['unattributed']['days']} chargeable day(s) not explained by evidence")
        if "BILLING_DISCREPANCY" in flags:
            blocking.append("billed D&D does not match the tariff calculation")
    try:
        kb = search_kb(t.text_masked + (" " + a["primary_cause"]["label"] if a["primary_cause"] else ""), masker, k_proc=2)
    except EmbeddingError:
        kb = {"procedures": [], "cases": [], "no_match": True}
    t.context = {**t.context, "analysis_flags": a["flags"], "primary_cause": a["primary_cause"],
                 "similar_cases": similar_cases(kb),
                 "kb_procedures": [{k: p[k] for k in ("doc_code", "version", "section", "section_title", "page", "link")}
                                   for p in kb.get("procedures", [])]}
    if blocking:
        return _manual(db, t, "Cannot draft safely: " + "; ".join(blocking) + ".", "insufficient_evidence")

    # 6. draft
    facts = build_facts(db, a, intents, lang)
    allowed = {x for x in (a["job_no"], a["bl_no"]) if x} | {c["container_no"] for c in a["dd"]["containers"]}
    meta, errors, out = {}, [], None
    for attempt in range(2):
        try:
            res = draft(facts, t.text_masked, lang, feedback="; ".join(errors) if errors else None)
        except LLMError as exc:
            meta = {"llm_error": str(exc)}
            break
        out, meta = res["output"], res["meta"]
        errors = validate(out, facts, allowed)
        trace_update(meta.get("trace_id"), ticket_id=t.id, validation_errors=errors,
                     outcome="invalid" if errors else "ok")
        meta["validation_errors"] = errors
        meta["attempts"] = attempt + 1
        if not errors:
            break
    if out is not None and not errors and "llm_error" not in meta:
        text, used = out["reply"], out["used_facts"]
        meta["kind"] = "llm"
    else:
        text, used = templates.fallback_draft(facts, lang)
        meta["kind"] = "fallback_template"
    t.draft_text = text
    t.draft_sources = [f for f in facts if f["id"] in used] or facts
    t.draft_meta = meta
    _set(db, t, "Pending review", "drafted", {"kind": meta["kind"], "prompt_version": meta.get("prompt_version"),
                                              "model": meta.get("model"), "validation_errors": len(errors)})
    return "Pending review"


def process_new(db: Session, masker: Masker, limit: int = 20) -> list[tuple[int, str]]:
    """Durable queue = tickets with status 'New' in PostgreSQL. Each ticket is taken with
    FOR UPDATE SKIP LOCKED, so any number of workers can run: none processes the same
    ticket twice and none waits for another's slow model call. Each ticket commits alone."""
    done = []
    for _ in range(limit):
        t = db.scalars(select(M.Ticket).where(M.Ticket.status == "New").order_by(M.Ticket.id)
                       .limit(1).with_for_update(skip_locked=True)).first()
        if t is None:
            break
        tid = t.id
        try:
            st = process_ticket(db, t, masker)
            masker.vault.flush(db)
            db.commit()
            done.append((tid, st))
        except Exception as exc:   # never lose the ticket: leave it for a person
            db.rollback()
            t = db.get(M.Ticket, tid)
            _manual(db, t, f"Automatic processing failed ({type(exc).__name__}); please handle manually.", "pipeline_error")
            db.commit()
            log.exception("ticket %s failed", tid)
            done.append((tid, "Manual reply needed"))
    return done
