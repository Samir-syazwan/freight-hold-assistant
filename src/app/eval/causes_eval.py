"""Score the analysis engine against hand labels (eval/cause_labels.json), plus D&D against
carrier invoices / billed lines, and citations against the PDF pages.

Usage: PYTHONPATH=src python -m app.eval.causes_eval -> logs/eval_causes.json
"""
from __future__ import annotations

import json
import re

import pymupdf
from sqlalchemy import select

from app import models as M
from app.analysis.engine import _analyze_job
from app.config import PROJECT_ROOT, get_settings
from app.db import SessionLocal
from app.privacy.dictionary import build_masker


def causes() -> dict:
    labels = json.loads((PROJECT_ROOT / "eval" / "cause_labels.json").read_text(encoding="utf-8"))["labels"]
    out = {"n": 0, "correct": 0, "with_cause_label": 0, "cause_correct": 0, "none_label": 0, "none_correct": 0,
           "invented_cause_on_none": 0, "evidence_dated_for_correct": 0, "conflict_flagged": 0, "conflict_n": 0,
           "timeline_ordered": 0, "rows": []}
    with SessionLocal() as db:
        m = build_masker(db)
        for jn, lab in labels.items():
            a = _analyze_job(db, jn, m, get_settings().scenario_today)   # uncached
            got = a["primary_cause"]["code"] if a["primary_cause"] else "NONE"
            ok = got in lab["accept"]
            out["n"] += 1
            out["correct"] += ok
            if "NONE" in lab["accept"] and len(lab["accept"]) == 1:
                out["none_label"] += 1
                out["none_correct"] += got == "NONE"
                out["invented_cause_on_none"] += got != "NONE"
            if any(c != "NONE" for c in lab["accept"]) and not lab.get("weak"):
                out["with_cause_label"] += 1
                out["cause_correct"] += ok
            if ok and got != "NONE":
                h = next(h for h in a["holds"] if h["cause"] == got)
                out["evidence_dated_for_correct"] += any(e["date"] and e["source"] in ("email", "document", "field") for e in h["evidence"])
            if lab.get("conflict"):
                out["conflict_n"] += 1
                out["conflict_flagged"] += any(f.split(":")[0] in ("MULTIPLE_CAUSES", "OVERLAPPING_CAUSES", "CONFLICTING_REFERENCES",
                                                                     "UNDATED_SIGNALS") for f in a["flags"]) or len(a["holds"]) > 1
            dates = [e["date"] for e in a["timeline"]]
            out["timeline_ordered"] += dates == sorted(dates)
            out["rows"].append({"job": jn, "expected": lab["accept"], "got": got, "ok": ok,
                                "flags": [f.split(":")[0] for f in a["flags"]], "payer": a["primary_cause"]["payer"] if a["primary_cause"] else None})
    out["accuracy"] = round(out["correct"] / out["n"], 3)
    return out


def dd_against_invoices() -> dict:
    sc = json.loads((PROJECT_ROOT / "logs" / "analysis_selfcheck.json").read_text())
    return {"invoice_emails": sc["dd_vs_invoice_emails"]["matched"], "invoice_total": sc["dd_vs_invoice_emails"]["total"],
            "billed_lines": sc["dd_vs_billed_lines"]}


def citation_pages() -> dict:
    """For the RAG test answers: does the cited page really contain the cited section heading?"""
    from app.rag.search import search_kb
    qs = json.loads((PROJECT_ROOT / "eval" / "rag_questions.json").read_text(encoding="utf-8"))["test"]
    ok = n = 0
    bad = []
    with SessionLocal() as db:
        m = build_masker(db)
        docs = {p.file: p.path for p in db.scalars(select(M.ProcedureDoc))}
    for q in qs:
        r = search_kb(q["q"], m)
        for p in r["procedures"]:
            file = p["link"].split("/files/procedures/")[1].split("#")[0].split("?")[0]
            page = int(p["link"].split("#page=")[1])
            with pymupdf.open(docs[file]) as d:
                text = d[page - 1].get_text()
            n += 1
            hit = re.search(rf"^\s*{re.escape(p['section'])}\.\s+{re.escape(p['section_title'][:20])}", text, re.M) is not None
            ok += hit
            if not hit:
                bad.append(f"{p['doc_code']} s{p['section']} p{page}")
    return {"citations_checked": n, "page_contains_section": ok, "rate": round(ok / n, 3) if n else None, "bad": bad[:10]}


if __name__ == "__main__":
    res = {"causes": causes(), "dd": dd_against_invoices(), "citations": citation_pages()}
    (PROJECT_ROOT / "logs" / "eval_causes.json").write_text(json.dumps(res, indent=2, default=str))
    c = res["causes"]
    print(json.dumps({k: v for k, v in c.items() if k != "rows"}, indent=2))
    for r in c["rows"]:
        if not r["ok"]:
            print("MISS", r)
    print("D&D:", res["dd"]); print("Citations:", res["citations"])
