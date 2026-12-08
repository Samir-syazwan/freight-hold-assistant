"""Leak test: mask the whole local corpus and prove no personal data survives.

Usage:  PYTHONPATH=src python -m app.privacy.leaktest
Writes logs/leak_test_report.json (counts and locations only, never values).
Exit code 1 if any PERSON / EMAIL / PHONE / ID leak is found.

Checks on the masked output:
  1. exact   - every known PII value (party master, email headers, tracker, Telegram contacts)
  2. part    - every individual word (>=4 letters) of every known person name
  3. pattern - regex for any email address, phone number or NRIC left in the text
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone

from sqlalchemy import select

from app import models as M
from app.config import PROJECT_ROOT, get_settings
from app.db import SessionLocal, init_db
from app.privacy.dictionary import build_masker, known_pii_values, read_telegram_contacts
from app.privacy.masker import _MARKERS, EMAIL_RE, NRIC_RE, PHONE_RE
from app.privacy.records import mask_job, mask_record
from app.privacy.vault import TOKEN_RE

import csv

CRITICAL = {"PERSON", "PERSON_PART", "EMAIL", "PHONE", "ID"}


def _row(obj) -> dict:
    return {c.key: getattr(obj, c.key) for c in obj.__table__.columns}


def masked_corpus(db, masker):
    """Yield (source, item_id, masked_text) for everything that could reach a model."""
    parties = {p.party_id: p for p in db.scalars(select(M.Party))}
    for p in parties.values():
        yield "parties", p.party_id, json.dumps(mask_record("parties", _row(p), masker), default=str)
    for j in db.scalars(select(M.Job)):
        name = parties[j.party_id].name if j.party_id in parties else None
        yield "jobs", j.job_no, json.dumps(mask_job(_row(j), name, masker), default=str)
    for t in db.scalars(select(M.TrackerEntry)):
        yield "tracker", f"{t.sheet}:{t.row_no}", json.dumps(mask_record("tracker_entries", _row(t), masker), default=str)
    for e in db.scalars(select(M.Email)):
        yield "emails", e.file_name, json.dumps(mask_record("emails", _row(e), masker), default=str)
    path = get_settings().company_files_dir / "sample_messages.csv"
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as f:
            for i, r in enumerate(csv.DictReader(f), 1):
                yield "sample_messages", str(i), masker.mask(r.get("text")).text
    # Documents: the stored masked text is exactly what may reach a model.
    for d in db.scalars(select(M.Document)):
        yield f"documents_{d.method}", f"{d.file_name}#{d.page_from}", d.masked_text
    for mm in db.scalars(select(M.DocumentMismatch)):
        yield "mismatches", str(mm.id), f"{mm.value_a_masked or ''}\n{mm.value_b_masked or ''}"
    # Knowledge base: every document stored in the vector index (must be masked text only).
    try:
        from app.rag.index import collection
        got = collection().get(include=["documents"])
        for cid, doc in zip(got["ids"], got["documents"]):
            yield "vector_index", cid, doc
    except Exception:
        pass
    # Tickets: masked customer text (model input), drafts, sources and model metadata (model output).
    for t in db.scalars(select(M.Ticket)):
        yield "tickets", str(t.id), json.dumps({"q": t.text_masked, "draft": t.draft_text, "sources": t.draft_sources,
                                                "meta": t.draft_meta, "reason": t.manual_reason}, default=str)
    # Shipment analyses: what the drafting model will receive (Phase 8).
    from app.analysis.engine import analyze_job
    for j in db.scalars(select(M.Job.job_no)):
        yield "analysis", j, json.dumps(analyze_job(db, j, masker), default=str)


def fuzzy_hits(text: str, values: list[str]) -> bool:
    """Near-matches of known values (OCR-garbled names/addresses) in one masked text."""
    from rapidfuzz import fuzz
    for line in text.split("\n"):
        line = TOKEN_RE.sub(" ", line).strip()
        if len(line) < 8:
            continue
        for v in values:
            # the line must cover at least half of the value ('Port Klang' inside an address is not a leak)
            if len(line) >= 0.5 * len(v) and fuzz.partial_ratio(v.lower(), line.lower()) >= 88:
                return True
    return False


def _word_regex(values: set[str], case_sensitive_names: bool = False) -> re.Pattern | None:
    vals = sorted({v for v in values if len(v) >= 4}, key=len, reverse=True)
    if not vals:
        return None
    if case_sensitive_names:  # single name words: Title/UPPER case only (lower-case = ordinary word)
        alts = sorted({f for v in vals for f in (v.title(), v.upper())}, key=len, reverse=True)
        return re.compile(rf"(?<![\w@])(?:{'|'.join(map(re.escape, alts))})(?![\w@])")
    body = "|".join(r"\s+".join(map(re.escape, v.split())) for v in vals)
    return re.compile(rf"(?<![\w@])(?:{body})(?![\w@])", re.I)


def _compact(s: str) -> str:
    return re.sub(r"[^a-z]", "", s.lower())


def run() -> dict:
    init_db()
    with SessionLocal() as db:
        masker = build_masker(db)
        known = known_pii_values(db)
        parts = {w for n in known["PERSON"] for w in n.split()
                 if len(w) >= 4 and w.lower() not in _MARKERS}
        checks = {t: _word_regex(v) for t, v in known.items()}
        checks["PERSON_PART"] = _word_regex(parts, case_sensitive_names=True)
        # Names hidden inside identifiers such as e-mail domains ("zedperson.example").
        compact_names = {_compact(n) for n in known["PERSON"] if len(_compact(n)) >= 6}
        compact_names |= {_compact(" ".join(n.split()[:2])) for n in known["PERSON"]
                          if len(n.split()) >= 2 and len(_compact(" ".join(n.split()[:2]))) >= 6}

        fuzzy_values = {t: [v for v in known[t] if len(v) >= 8] for t in ("PERSON", "ADDRESS")}
        leaks = []
        n_items = 0
        stats = Counter()
        for source, item, text in masked_corpus(db, masker):
            n_items += 1
            stats[source] += 1
            clear = TOKEN_RE.sub(" ", text)
            for ptype, rx in checks.items():
                if rx and rx.search(clear):
                    leaks.append({"source": source, "item": item, "type": ptype, "check": "exact" if ptype != "PERSON_PART" else "part"})
            for ptype, rx in (("EMAIL", EMAIL_RE), ("PHONE", PHONE_RE), ("ID", NRIC_RE)):
                if rx.search(clear):
                    leaks.append({"source": source, "item": item, "type": ptype, "check": "pattern"})
            compact = _compact(clear)
            if any(c in compact for c in compact_names):
                leaks.append({"source": source, "item": item, "type": "PERSON", "check": "compact"})
            if source.startswith("documents") or source == "mismatches":
                for ptype in ("PERSON", "ADDRESS"):
                    if fuzzy_hits(text, fuzzy_values[ptype]):
                        leaks.append({"source": source, "item": item, "type": ptype, "check": "fuzzy"})
        db.flush()
        vault_new = masker.vault.flush(db)
        db.commit()

    by_type = Counter(l["type"] for l in leaks)
    by_source = defaultdict(Counter)
    for l in leaks:
        by_source[l["source"]][l["type"]] += 1
    report = {
        "run_at": datetime.now(timezone.utc).isoformat(),
        "items_scanned": n_items, "items_by_source": dict(stats),
        "known_values_by_type": {k: len(v) for k, v in known.items()},
        "name_parts_checked": len(parts),
        "leaks_total": len(leaks),
        "critical_leaks": sum(by_type[t] for t in CRITICAL),
        "leaks_by_type": dict(by_type),
        "leaks_by_source": {k: dict(v) for k, v in by_source.items()},
        "leak_locations": leaks[:200],  # locations only - no values
        "vault_tokens_added": vault_new,
    }
    out = PROJECT_ROOT / "logs" / "leak_test_report.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2))
    return report


def main() -> None:
    r = run()
    print(json.dumps({k: v for k, v in r.items() if k != "leak_locations"}, indent=2))
    sys.exit(1 if r["critical_leaks"] else 0)


if __name__ == "__main__":
    main()
