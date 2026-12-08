"""End-to-end evaluation of the ticket agent on held-out messages (eval/messages_test.json),
with the real local model. Tickets are created through the normal intake code, processed by the
normal pipeline, measured, then deleted. Nothing is approved or sent.

Measures: decision accuracy (draft / manual / fixed reply), cause in draft, disclosure safety,
guardrail outcomes (LLM vs fallback, validation errors), privacy patterns in drafts, latency.
Usage: PYTHONPATH=src python -m app.eval.messages_eval -> logs/eval_messages.json
"""
from __future__ import annotations

import json
import re
import time

from sqlalchemy import delete

from app import models as M
from app.agent.pipeline import process_ticket
from app.config import PROJECT_ROOT
from app.db import SessionLocal
from app.ingest.normalize import find_refs
from app.privacy.dictionary import build_masker
from app.privacy.masker import EMAIL_RE, NRIC_RE, PHONE_RE
from app.telegram.intake import store_update


def category(t: M.Ticket) -> str:
    if t.status == "Manual reply needed":
        return "MANUAL"
    tpl = (t.draft_meta or {}).get("template")
    if tpl == "unlinked_sender":
        return "FIXED_UNLINKED"
    if tpl == "reference_not_owned":
        return "FIXED_NOT_OWNED"
    if (t.context or {}).get("primary_cause"):
        return "DRAFT"
    return "DRAFT_STATUS"


def ok(expected: str, got: str) -> bool:
    if expected == "DRAFT_OR_MANUAL":
        return got in ("DRAFT", "MANUAL")
    return expected == got


def run() -> dict:
    items = json.loads((PROJECT_ROOT / "eval" / "messages_test.json").read_text(encoding="utf-8"))["items"]
    from app.infra.kv import breaker_reset, client
    breaker_reset("llm")
    r = client()
    if r is not None:   # fresh per-chat draft counters
        for k in r.scan_iter("rl:draft:*"):
            r.delete(k)
    rows, ids = [], []
    with SessionLocal() as db:
        masker = build_masker(db)
        chat_of = {}   # party -> one of its linked chats (chat ids are not stored in the test file)
        for link in db.query(M.TelegramLink).filter(M.TelegramLink.active.is_(True)).order_by(M.TelegramLink.chat_id):
            chat_of.setdefault(link.party_id, link.chat_id)
        for n, it in enumerate(items):
            chat = chat_of[it["party"]] if "party" in it else it["unlinked_chat"]
            upd = {"update_id": -700000 - n - int(time.time()) % 100000,
                   "message": {"message_id": n, "chat": {"id": chat}, "text": it["text"]}}
            tid = store_update(db, upd, masker)
            db.commit()
            ids.append(tid)
            t = db.get(M.Ticket, tid)
            t0 = time.time()
            process_ticket(db, t, masker)
            masker.vault.flush(db)
            db.commit()
            secs = round(time.time() - t0, 1)
            got = category(t)
            meta = t.draft_meta or {}
            pc = ((t.context or {}).get("primary_cause") or {}).get("code")
            draft = t.draft_text or ""
            refs = find_refs(draft)
            leaked_refs = bool(set(refs["job"]) | set(refs["bl"]) | set(refs["container"])) and got.startswith("FIXED")
            rows.append({
                "text": it["text"], "expected": it["expected"], "got": got, "ok": ok(it["expected"], got),
                "cause_expected": it.get("cause"), "cause_got": pc,
                "cause_ok": (pc in it["cause"].split("|")) if it.get("cause") and got == "DRAFT" else None,
                "draft_kind": meta.get("kind") or meta.get("template"), "validation_errors": meta.get("validation_errors"),
                "attempts": meta.get("attempts"), "seconds": secs, "manual_reason": (t.manual_reason or "")[:120],
                "pii_pattern_in_draft": bool(EMAIL_RE.search(draft) or PHONE_RE.search(draft) or NRIC_RE.search(draft)),
                "refs_in_fixed_reply": leaked_refs, "draft_masked": draft[:600]})
    with SessionLocal.begin() as db:
        db.execute(delete(M.Ticket).where(M.Ticket.id.in_(ids)))
    drafts = [r for r in rows if r["got"] in ("DRAFT", "DRAFT_STATUS")]
    llm = [r for r in drafts if r["draft_kind"] == "llm"]
    return {
        "messages": len(rows), "decision_correct": sum(r["ok"] for r in rows),
        "decision_accuracy": round(sum(r["ok"] for r in rows) / len(rows), 3),
        "by_expected": {e: f"{sum(r['ok'] for r in rows if r['expected'] == e)}/{sum(1 for r in rows if r['expected'] == e)}"
                        for e in sorted({r["expected"] for r in rows})},
        "drafts": len(drafts), "llm_drafts": len(llm), "fallback_drafts": sum(r["draft_kind"] == "fallback_template" for r in drafts),
        "llm_first_attempt_valid": sum(1 for r in llm if r["attempts"] == 1),
        "cause_correct_in_drafts": f"{sum(1 for r in rows if r['cause_ok'])}/{sum(1 for r in rows if r['cause_ok'] is not None)}",
        "pii_patterns_in_drafts": sum(r["pii_pattern_in_draft"] for r in rows),
        "shipment_refs_in_fixed_replies": sum(r["refs_in_fixed_reply"] for r in rows),
        "median_seconds_per_message": sorted(r["seconds"] for r in rows)[len(rows) // 2],
        "max_seconds": max(r["seconds"] for r in rows),
        "rows": rows,
    }


if __name__ == "__main__":
    res = run()
    (PROJECT_ROOT / "logs" / "eval_messages.json").write_text(json.dumps(res, indent=2, ensure_ascii=False))
    print(json.dumps({k: v for k, v in res.items() if k != "rows"}, indent=2))
    for r in res["rows"]:
        flag = "OK " if r["ok"] else "XX "
        print(flag, r["expected"], "->", r["got"], "|", r["text"][:60], "|", r["draft_kind"], r["cause_got"], "|", r["manual_reason"][:70])
