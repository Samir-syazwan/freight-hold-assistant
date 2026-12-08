"""Masked evidence dossiers for hand-labelling (the engine is NOT run here).
Usage: PYTHONPATH=src python -m app.eval.dossier > logs/eval_dossiers.txt"""
import random
import re

from sqlalchemy import select

from app import models as M
from app.db import SessionLocal
from app.privacy.dictionary import build_masker


def sample_jobs(db) -> list[str]:
    jobs = list(db.scalars(select(M.Job).order_by(M.Job.job_no)))
    rnd = random.Random(1212)                       # fixed seed, chosen before labelling
    imp = [j.job_no for j in jobs if j.direction == "IMPORT"]
    exp = [j.job_no for j in jobs if j.direction == "EXPORT"]
    open_ = [j.job_no for j in jobs if j.status != "CLS"]
    pick = set(rnd.sample(imp, 20)) | set(rnd.sample(exp, 10)) | set(open_)
    return sorted(pick)


def main():
    with SessionLocal() as db:
        m = build_masker(db)
        for jn in sample_jobs(db):
            j = db.get(M.Job, jn)
            print(f"\n##### {jn} {j.direction} status={j.status} eta/etd={j.eta_etd} carrier={j.carrier_code}")
            for c in db.scalars(select(M.Container).where(M.Container.job_no == jn)):
                print(f"  cntr {c.container_no} {c.size_ft}ft disch={c.discharge_date} out={c.gate_out_date} in={c.gate_in_date} ret={c.empty_return_date}")
            for k in db.scalars(select(M.CustomsDeclaration).where(M.CustomsDeclaration.job_no == jn)):
                print(f"  customs {k.form_type} {k.status} submitted={k.submit_date} approved={k.approval_date}")
            for p in db.scalars(select(M.Permit).where(M.Permit.job_no == jn)):
                print(f"  permit {p.permit_type} {p.status} applied={p.applied_date} approved={p.approved_date}")
            for t in db.scalars(select(M.TrackerEntry).where(M.TrackerEntry.job_no == jn)):
                print(f"  tracker [{t.status}] {m.mask(t.remarks or '').text}")
            ids = [i for i, c in db.execute(select(M.EmailLink.email_id, M.EmailLink.conflict).where(M.EmailLink.job_no == jn)).all() if not c]
            for e in db.scalars(select(M.Email).where(M.Email.id.in_(ids)).order_by(M.Email.sent_at)):
                body = re.split(r"\n\s*(Best regards|Regards|Thanks|Terima kasih)", m.mask(e.body).text)[0]
                body = re.sub(r"\s+", " ", re.sub(r"^(Dear|Hi|Hello)[^\n]*\n", "", body.strip())).strip()
                print(f"  email {e.sent_at:%Y-%m-%d} {m.mask(e.subject).text[:50]} :: {body[:150]}")
            for d in db.scalars(select(M.Document).where(M.Document.job_no == jn, M.Document.doc_type == "NOTICE")):
                print(f"  notice {re.sub(chr(10), ' ', d.masked_text)[:160]}")
            for x in db.scalars(select(M.DocumentMismatch).where(M.DocumentMismatch.job_no == jn, M.DocumentMismatch.verdict == "mismatch")):
                print(f"  doc-mismatch {x.check}: {x.value_a_masked} vs {x.value_b_masked}")


if __name__ == "__main__":
    main()
