"""Development self-check of the analysis engine over all jobs (not the final evaluation,
which uses a held-out question set in Phase 12).

  - D&D: calculated vs billed DEM/DET/STO lines, and vs the carriers' 'D&D invoice'
    emails (independent statement of discharge, return, free days, chargeable days, total).
  - Coverage: charged jobs with an attributed cause, flags, cause distribution.
Usage: PYTHONPATH=src python -m app.analysis.selfcheck   -> logs/analysis_selfcheck.json
"""
from __future__ import annotations

import json
import re
from collections import Counter
from decimal import Decimal

from sqlalchemy import select

from app import models as M
from app.analysis.engine import analyze_job
from app.config import PROJECT_ROOT
from app.db import SessionLocal
from app.ingest.normalize import parse_date
from app.privacy.dictionary import build_masker

INV_RE = re.compile(r"D&D invoice for B/L (\w+)\. Discharge date (\S+), empty return (\S+)\. Combined free time (\d+) days, "
                    r"(\d+) chargeable day\(s\)\. Total RM (\d[\d,]*(?:\.\d{2})?)", re.I)


def run() -> dict:
    with SessionLocal() as db:
        masker = build_masker(db)
        jobs = list(db.scalars(select(M.Job).order_by(M.Job.job_no)))
        results = {j.job_no: analyze_job(db, j.job_no, masker) for j in jobs}
        bl_to_job = {j.bl_no: j.job_no for j in jobs}
        invoices = []
        for e in db.scalars(select(M.Email).where(M.Email.subject.like("D&D invoice%"))):
            m = INV_RE.search(re.sub(r"\s+", " ", e.body))
            if m:
                invoices.append((e.file_name, bl_to_job.get(m[1]), parse_date(m[2]), parse_date(m[3]),
                                 int(m[4]), int(m[5]), Decimal(m[6].replace(",", ""))))

    billed = Counter()
    for r in results.values():
        for b in r["dd"]["billed"]:
            billed[b["status"]] += 1
    inv_ok, inv_diff = 0, []
    for fn, jn, dis, ret, free, charg, total in invoices:
        r = results.get(jn)
        if not r:
            inv_diff.append({"email": fn, "issue": "B/L not in job system"}); continue
        rows = [c for c in r["dd"]["containers"] if c["start"] == dis.isoformat() and c["end"] == ret.isoformat()]
        calc_total = sum(Decimal(c["amount"]) for c in rows)
        ok = bool(rows) and rows[0]["free_days"] == free and rows[0]["chargeable_days"] == charg and calc_total == total
        if ok:
            inv_ok += 1
        else:
            inv_diff.append({"email": fn, "job": jn, "stated": [str(dis), str(ret), free, charg, str(total)],
                             "calculated": [(c["start"], c["end"], c["free_days"], c["chargeable_days"], c["amount"]) for c in r["dd"]["containers"]]})
    charged = [r for r in results.values() if r["dd"]["chargeable_days"] > 0]
    report = {
        "jobs": len(results),
        "dd_vs_billed_lines": dict(billed),
        "dd_vs_invoice_emails": {"matched": inv_ok, "total": len(invoices), "differences": inv_diff},
        "charged_jobs": len(charged),
        "charged_jobs_with_cause": sum(1 for r in charged if r["dd"]["by_cause"]),
        "charged_jobs_fully_attributed": sum(1 for r in charged if r["dd"]["by_cause"] and r["dd"]["unattributed"]["days"] == 0),
        "primary_cause_distribution": dict(Counter(r["primary_cause"]["code"] if r["primary_cause"] else None
                                                   for r in results.values()).most_common()),
        "flags": dict(Counter(f.split(":")[0] for r in results.values() for f in r["flags"]).most_common()),
        "open_jobs": {jn: {"status": r["status"], "primary": r["primary_cause"] and r["primary_cause"]["code"],
                           "accruing_total": r["dd"]["total"], "flags": [f.split(":")[0] for f in r["flags"]]}
                      for jn, r in results.items() if r["status"] not in ("CLS",)},
    }
    (PROJECT_ROOT / "logs" / "analysis_selfcheck.json").write_text(json.dumps(report, indent=2, default=str))
    return report


if __name__ == "__main__":
    r = run()
    print(json.dumps({k: v for k, v in r.items() if k != "dd_vs_invoice_emails"} | {
        "dd_vs_invoice_emails": {k: v for k, v in r["dd_vs_invoice_emails"].items() if k != "differences"}}, indent=2, default=str))
    for d in r["dd_vs_invoice_emails"]["differences"][:10]:
        print("INVOICE DIFF", d)
