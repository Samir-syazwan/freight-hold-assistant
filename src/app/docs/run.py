"""Document pipeline: cached page text -> segments -> fields -> job links -> masked text -> mismatches.

Usage: PYTHONPATH=src python -m app.docs.run [--redact]
Run `python -m app.docs.cache` first (OCR is cached by file hash).
"""
from __future__ import annotations

import json
import logging
import re
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from sqlalchemy import insert, select, text

from app import models as M
from app.config import get_settings
from app.db import SessionLocal, init_db
from app.docs.cache import load_pages
from app.docs.classify import is_id_card, split_document
from app.docs.extract import sha256_file
from app.docs.fields import extract_fields
from app.docs.mismatch import check_against_job, find_mismatches
from app.ingest.normalize import norm_bl, norm_job
from app.privacy.dictionary import build_masker
from app.privacy.ocr_filter import build_vocabulary, filter_ocr_text

log = logging.getLogger("docs.run")
LOW_QUALITY = 0.85
ID_WITHHELD = "[ID DOCUMENT COPY - content withheld from AI]"
# Link priority (lower = stronger evidence).
PRIORITY = {"job_no": 0, "bl_no": 1, "form_no": 2, "permit_no": 2, "invoice_via_pl": 3,
            "bundle": 4, "containers": 5}


def _jsonable(v):
    if isinstance(v, Decimal):
        return float(v) if v != v.to_integral() else int(v)
    if isinstance(v, dict):
        return {k: _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x) for x in v]
    return v if not hasattr(v, "isoformat") else v.isoformat()


def _name_refs(file_name: str) -> dict:
    """Identifiers in file names such as K1_IM260002.pdf, BL_PLCN26188348.pdf, INV_EI-26-1018.pdf."""
    stem = Path(file_name).stem.replace("_", " ")  # '_' is a word char: breaks \b in ID patterns
    return {"job_no": norm_job(stem), "bl_no": norm_bl(stem),
            "invoice_no": m.group(0) if (m := re.search(r"[A-Z]{2}-\d{2}-\d{3,5}", stem)) else None}


def link(seg_fields: dict, file_refs: dict, idx: dict) -> tuple[str | None, str | None, bool, str | None]:
    """Vote by evidence strength; report conflicts instead of guessing."""
    votes: list[tuple[int, str, str]] = []

    def vote(job, method):
        if job:
            votes.append((PRIORITY[method], method, job))

    for j in seg_fields.get("job_nos", []) + ([file_refs["job_no"]] if file_refs.get("job_no") else []):
        vote(j if j in idx["jobs"] else None, "job_no")
    for bl in set(([seg_fields.get("bl_no")] if seg_fields.get("bl_no") else []) + seg_fields.get("bl_nos", [])
                  + ([file_refs["bl_no"]] if file_refs.get("bl_no") else [])):
        for j in idx["bl"].get(bl, ()):
            vote(j, "bl_no")
    if seg_fields.get("form_no"):
        vote(idx["form"].get(seg_fields["form_no"]), "form_no")
    if seg_fields.get("permit_no"):
        vote(idx["permit"].get(seg_fields["permit_no"]), "permit_no")
    inv = seg_fields.get("invoice_no") or file_refs.get("invoice_no")
    if inv and seg_fields["doc_type"] == "INV":
        for j in idx["inv"].get(inv, ()):
            vote(j, "invoice_via_pl")
    cj = {j for c in seg_fields.get("containers", []) for j in idx["cntr"].get(c, ())}
    for j in cj:
        vote(j, "containers")
    if not votes:
        return None, None, False, None
    votes.sort()
    _, best_m, best_j = votes[0]
    strong = {j for p, _, j in votes if p <= PRIORITY["invoice_via_pl"]}
    others = {j for _, _, j in votes} - {best_j}
    # Conflict = identifiers disagree: two strong references, or containers
    # belonging to a different job than the document's own reference.
    conflict = len(strong) > 1 or bool(cj - {best_j}) or (not strong and len(cj) > 1)
    note = f"other evidence points to {sorted(others)}" if others else None
    return best_j, best_m, conflict, note


def run(redact: bool = False) -> dict:
    init_db()
    s = get_settings()
    folder = s.exports_dir / "documents"
    with SessionLocal() as db:
        masker = build_masker(db)
        vocab = build_vocabulary(db, masker)
        jobs = {j.job_no: j for j in db.scalars(select(M.Job))}
        carriers = set(db.scalars(select(M.RefCarrierTariff.carrier_code)))
        idx = {"jobs": set(jobs), "bl": defaultdict(set), "cntr": defaultdict(set),
               "form": {c.form_no: c.job_no for c in db.scalars(select(M.CustomsDeclaration)) if c.form_no},
               "permit": {p.permit_no: p.job_no for p in db.scalars(select(M.Permit)) if p.permit_no},
               "inv": defaultdict(set)}
        for j in jobs.values():
            if j.bl_no:
                idx["bl"][j.bl_no].add(j.job_no)
        job_cntrs = defaultdict(set)
        for c in db.scalars(select(M.Container)):
            idx["cntr"][c.container_no].add(c.job_no)
            job_cntrs[c.job_no].add(c.container_no)

        # Pass 1: segment + fields for every file.
        files = []
        for path in sorted(folder.glob("*.pdf")):
            sha = sha256_file(path)
            pages = load_pages(db, path.name, sha)
            if not pages:
                log.warning("not cached: %s (run app.docs.cache)", path.name)
                continue
            segs = split_document(pages)
            flds = [extract_fields(sg) for sg in segs]
            for f in flds:  # a B/L must carry a known carrier prefix (else e.g. a misread container)
                f["bl_nos"] = [b for b in f["bl_nos"] if b[:4] in carriers]
                if f.get("bl_no") and f["bl_no"][:4] not in carriers:
                    f["bl_no"] = f["bl_nos"][0] if f["bl_nos"] else None
            files.append((path, sha, segs, flds))
        # Invoice -> B/L map from packing lists (invoices carry no B/L).
        for _, _, segs, flds in files:
            for f in flds:
                if f["doc_type"] == "PL" and f.get("invoice_no") and f.get("bl_no"):
                    idx["inv"][f["invoice_no"]] |= idx["bl"].get(f["bl_no"], set())

        # Pass 2: link, mask, persist.
        docs_rows = []
        for path, sha, segs, flds in files:
            refs = _name_refs(path.name)
            linked = [link(f, refs, idx) for f in flds]
            bundle_jobs = {l[0] for l in linked if l[0]}
            for sg, f, (job, method, conflict, note) in zip(segs, flds, linked):
                if not job and len(bundle_jobs) == 1:  # e.g. ID card inside a job bundle
                    job, method = next(iter(bundle_jobs)), "bundle"
                sensitive = sg.doc_type == "ID_CARD" or any(is_id_card(p) for p in sg.pages)
                ocr = any(p.method == "ocr" for p in sg.pages)
                conf = sum(p.mean_conf for p in sg.pages) / len(sg.pages)
                if sensitive:
                    masked = ID_WITHHELD
                elif ocr:  # default-deny: only known business vocabulary survives
                    body, _, dropped = filter_ocr_text(masker.mask(sg.text, fuzzy=True).text, vocab)
                    note = f"[OCR scan, mean confidence {conf:.2f}"
                    note += ", LOW QUALITY - verify against the original]" if conf < LOW_QUALITY else "]"
                    masked = note + "\n" + body
                else:
                    masked = masker.mask(sg.text).text
                docs_rows.append({
                    "file_name": path.name, "file_sha256": sha,
                    "page_from": sg.pages[0].page_no, "page_to": sg.pages[-1].page_no,
                    "doc_type": sg.doc_type, "method": "ocr" if ocr else "text",
                    "mean_conf": round(conf, 4),
                    "job_no": job, "link_method": method, "link_conflict": conflict, "link_note": note,
                    "is_sensitive": sensitive,
                    "fields": {} if sensitive else _jsonable(f),
                    "masked_text": masked,
                })

    with SessionLocal.begin() as db:
        db.execute(text("TRUNCATE document_mismatches, documents RESTART IDENTITY CASCADE"))
        ids = db.execute(insert(M.Document).returning(M.Document.id), docs_rows).scalars().all()
        for r, i in zip(docs_rows, ids):
            r["id"] = i
        by_job = defaultdict(list)
        for r in docs_rows:
            if r["job_no"] and not r["is_sensitive"] and not r["link_conflict"]:
                by_job[r["job_no"]].append(r)
        mm = []
        for job_no, docs in by_job.items():
            j = jobs[job_no]
            mm += find_mismatches(job_no, j.direction, docs)
            for d in docs:
                mm += check_against_job({"job_no": job_no, "bl_no": j.bl_no}, job_cntrs[job_no], d)
        for m in mm:
            for side in ("a", "b"):
                v = m[f"value_{side}"]
                m[f"value_{side}_masked"] = masker.mask(v, fuzzy=True).text if v else v
        if mm:
            db.execute(insert(M.DocumentMismatch), mm)
        masker.vault.flush(db)

    from app.infra.kv import cache_bump
    cache_bump("analysis")
    if redact:
        _redact_all(files, docs_rows, masker, vocab)

    stats = {
        "files": len(files), "documents": len(docs_rows),
        "by_type": dict(Counter(r["doc_type"] for r in docs_rows)),
        "bundles": sum(1 for _, _, segs, _ in files if len(segs) > 1),
        "ocr_docs": sum(r["method"] == "ocr" for r in docs_rows),
        "linked": sum(bool(r["job_no"]) for r in docs_rows),
        "unlinked": sum(not r["job_no"] for r in docs_rows),
        "link_conflicts": sum(r["link_conflict"] for r in docs_rows),
        "link_methods": dict(Counter(r["link_method"] for r in docs_rows)),
        "id_cards_quarantined": sum(r["is_sensitive"] for r in docs_rows),
        "mismatches": dict(Counter((m["check"], m["verdict"]) for m in mm).most_common()),
    }
    return {k: (str(v) if isinstance(v, dict) and any(isinstance(x, tuple) for x in v) else v) for k, v in stats.items()}


def _redact_all(files, docs_rows, masker, vocab) -> None:
    from app.docs.redact import redact_page, save_redacted
    out = get_settings().data_dir / "redacted"
    sens = {(r["file_name"], p) for r in docs_rows if r["is_sensitive"]
            for p in range(r["page_from"], r["page_to"] + 1)}
    for path, _, segs, _ in files:
        for sg in segs:
            for p in sg.pages:
                if p.method == "ocr":
                    im = redact_page(path, p, masker, (path.name, p.page_no) in sens, vocab)
                    save_redacted(im, out, path.name, p.page_no)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print(json.dumps(run(redact="--redact" in sys.argv), indent=2, default=str))
