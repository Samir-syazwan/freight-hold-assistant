"""Turn the (masked) shipment analysis + current procedures into numbered facts.

The drafting model sees only these facts. Each fact carries its source so the reviewer can
check it (POL-02 s2.2). Closed cases are attached for the reviewer only - never as facts.
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as M
from app.agent.labels_ms import CAUSE_MS, PAYER_MS
from app.analysis.causes import CAUSES
from app.rag.search import link

STATUS_TEXT = {"HLD": "on hold", "QRY": "under query", "REL": "released", "CLS": "completed",
               "OPN": "open", "BKD": "booked"}   # legacy status codes (assumption, see PROGRESS.md)


def _procedure_section(db: Session, doc_code: str, title_prefix: str) -> M.KbChunk | None:
    return db.scalar(select(M.KbChunk).where(M.KbChunk.doc_code == doc_code, M.KbChunk.status == "Current",
                                             M.KbChunk.section_title.ilike(f"{title_prefix}%")))


def _cite(c: M.KbChunk) -> dict:
    return {"type": "procedure", "doc_code": c.doc_code, "version": c.version, "section": c.section,
            "section_title": c.section_title, "page": c.page, "link": link("procedure", c.file, c.page)}


def _body(c: M.KbChunk) -> str:
    """Section text without heading lines and without sub-section numbers ('4.1 ')."""
    items = [re.sub(r"^\d+\.\d+\s+", "", line).strip().rstrip(".") for line in c.masked_text.split("\n")[2:]]
    return "; ".join(i for i in items if i) + "."


def build_facts(db: Session, a: dict, intents: list[str], lang: str = "en") -> list[dict]:
    facts: list[dict] = []

    def add(text: str, source: dict, required: bool = False):
        facts.append({"id": f"F{len(facts) + 1}", "text": text, "source": source, "required": required})

    status = STATUS_TEXT.get(a["status"] or "", a["status"])
    cntrs = ", ".join(c["container_no"] for c in a["dd"]["containers"])
    add(f"Shipment {a['job_no']} ({a['direction'].lower()}), B/L {a['bl_no']}, container(s) {cntrs}, vessel {a['vessel']}, "
        f"{'ETA' if a['direction'] == 'IMPORT' else 'ETD'} {a['eta_etd']}. Current status: {status}.",
        {"type": "field", "ref": f"LEGACY_JOB_LIST {a['job_no']}"})

    pc = a.get("primary_cause")
    hold = next((h for h in a["holds"] if pc and h["cause"] == pc["code"]), None)
    if pc and hold:
        period = (f"since {hold['start']}; this issue is still open" if hold["open"]
                  else f"from {hold['start']} until it was resolved on {hold['end']}") if hold["start"] else "(date not recorded)"
        ev = ", ".join(sorted({e["source"] for e in hold["evidence"]}))
        label = pc["label"] + (f" (Malay wording to use: '{CAUSE_MS[pc['code']]}')" if lang == "ms" and pc["code"] in CAUSE_MS else "")
        if lang == "ms" and hold["start"]:
            ms_period = (f"sejak {hold['start']} dan masih belum selesai" if hold["open"]
                         else f"dari {hold['start']} sehingga diselesaikan pada {hold['end']}")
            period += f" (Malay wording to use: '{ms_period}')"
        add(f"Main reason for the hold/delay: {label}, {period}.",
            {"type": "evidence", "refs": [e["ref"] for e in hold["evidence"]][:6], "kinds": ev},
            required=bool({"hold_reason", "dd_charges", "documents_needed"} & set(intents)))
        doc_code = pc["procedure"].split()[0]
        resp = _procedure_section(db, doc_code, "Charges") or _procedure_section(db, doc_code, "Charges and responsibility")
        payer = pc["payer"] + (f" (Malay wording to use: '{PAYER_MS[pc['payer']]}')" if lang == "ms" and pc["payer"] in PAYER_MS else "")
        add(f"Under the company procedure, delay and D&D from this cause are for: {payer}.",
            _cite(resp) if resp else {"type": "procedure", "doc_code": pc["procedure"]})
        # Documents are only asked for while the issue is still open.
        if hold["open"] and ("documents_needed" in intents or "hold_reason" in intents):
            docs = _procedure_section(db, doc_code, "Documents required")
            if docs:
                add(f"Documents needed from the customer: {_body(docs)}", _cite(docs),
                    required="documents_needed" in intents)
        others = [h for h in a["holds"] if h["cause"] != pc["code"] and h["start"]]
        for h in others[:2]:
            add(f"Another recorded issue: {h['label']}, from {h['start']} to {h['end'] if not h['open'] else 'now'}.",
                {"type": "evidence", "refs": [e["ref"] for e in h["evidence"]][:4]})

    d = a["dd"]
    if "dd_charges" in intents and d["containers"]:
        c0 = d["containers"][0]
        add(f"Free time: {d['free_days']} days, starting {'at discharge' if a['direction'] == 'IMPORT' else 'when the empty container was picked up'}; "
            f"free time ended on {c0['free_time_ends']}.",
            {"type": "procedure", "doc_code": "TAR-01", "section": "1-2"})
        per = "; ".join(f"container {c['container_no']} ({c['size_ft']}ft): {c['chargeable_days']} day(s) over free time, RM {c['amount']}"
                        for c in d["containers"])
        add(f"D&D calculated by the system{' up to today (still accruing)' if d['accruing'] else ''}: {per}. "
            f"Total RM {d['total']}.", {"type": "calculation", "rules": d["rules"]}, required=True)
        for r in d["by_cause"]:
            add(f"Of the {d['chargeable_days']} chargeable day(s), {r['days_caused']} day(s) (RM {r['amount']}) are due to "
                f"{r['label']}; payable by: {r['payer']}.", {"type": "calculation", "rules": "POL-01 v2 s2.2-2.3", "procedure": r["procedure"]})
    return facts


def similar_cases(search_result: dict) -> list[dict]:
    """For the reviewer only (history, not rules)."""
    return [{"case_id": c["case_id"], "quality": c["quality"], "warnings": c["warnings"], "note": c["note"],
             "link": c["sections"][0]["link"] if c["sections"] else None} for c in search_result.get("cases", [])]
