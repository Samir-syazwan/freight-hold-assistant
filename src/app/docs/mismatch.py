"""Document mismatch detection (consignee/party, weight, quantity, references).

Verdicts: "same", "cosmetic" (punctuation, legal-suffix spelling, OCR letter
slips, rounding) or "mismatch" (a real difference staff must act on).
"""
from __future__ import annotations

import re
from decimal import Decimal
from itertools import combinations

from rapidfuzz import fuzz

_SUFFIX = [(r"\bSDN\.?\s*BHD\.?\b", "SDN BHD"), (r"\bBERHAD\b", "BHD"), (r"\bLIMITED\b", "LTD"),
           (r"\bCOMPANY\b", "CO"), (r"\bCO\.?\s*,?\s*LTD\.?\b", "CO LTD"), (r"&", " AND ")]
WEIGHT_TOL_KG, WEIGHT_TOL_PCT = Decimal("1"), Decimal("0.005")


LEGAL_PAIRS = ("SDN BHD", "CO LTD", "PTE LTD")
LEGAL_SINGLE = ("BHD", "LTD", "GMBH", "ENTERPRISE", "BERHAD", "LLC")
OCR_UNCERTAIN_CONF = 0.90


def norm_name(s: str) -> str:
    s = s.upper()
    for pat, rep in _SUFFIX:
        s = re.sub(pat, rep, s)
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    words = re.sub(r"\s+", " ", s).strip().split()
    # Drop the trailing legal form, also when OCR garbled it ('SDE TND' for 'SDN BHD').
    if len(words) > 2 and max(fuzz.ratio(" ".join(words[-2:]), p) for p in LEGAL_PAIRS) >= 60:
        words = words[:-2]
    elif len(words) > 1 and max(fuzz.ratio(words[-1], w) for w in LEGAL_SINGLE) >= 67:
        words = words[:-1]
    return " ".join(words)


def compare_names(a: str | None, b: str | None) -> str | None:
    if not a or not b:
        return None
    na, nb = norm_name(a), norm_name(b)
    if na == nb:
        return "same" if a.strip() == b.strip() else "cosmetic"
    ta, tb = na.split(), nb.split()

    def unmatched(x, y):
        return [w for w in x if not any(fuzz.ratio(w, v) >= 80 for v in y)]
    if unmatched(ta, tb) or unmatched(tb, ta) or abs(len(ta) - len(tb)) > 0:
        return "mismatch"
    return "cosmetic"  # same words, letter-level differences (typically OCR)


def compare_weights(a: Decimal | None, b: Decimal | None) -> str | None:
    if a is None or b is None:
        return None
    d = abs(a - b)
    if d == 0:
        return "same"
    return "cosmetic" if d <= max(WEIGHT_TOL_KG, max(a, b) * WEIGHT_TOL_PCT) else "mismatch"


def compare_exact(a, b) -> str | None:
    if a is None or b is None:
        return None
    return "same" if a == b else "mismatch"


def _ocr_lost_words(da: dict, va: str, db: dict, vb: str) -> bool:
    """True if the shorter name comes from an OCR page and its words are a subset of the longer one."""
    (ds, s), (_, l) = sorted([(da, norm_name(va).split()), (db, norm_name(vb).split())], key=lambda x: len(x[1]))
    if ds.get("method") != "ocr" or len(s) >= len(l):
        return False
    return all(any(fuzz.ratio(w, v) >= 80 for v in l) for w in s)


# Which fields are compared, per check: list of (doc_type, field).
def checks_for(direction: str) -> dict[str, list[tuple[str, str]]]:
    if direction == "IMPORT":
        party = [("BL", "consignee"), ("INV", "buyer"), ("PL", "consignee"), ("K1", "party")]
    else:
        party = [("BL", "shipper"), ("INV", "seller"), ("K2", "party")]
    return {
        "party": party,
        "gross_weight": [("BL", "gross_kg"), ("PL", "gross_kg")],
        "packages": [("BL", "packages"), ("PL", "total_cartons")],
        "quantity": [("INV", "total_qty"), ("K1", "quantity"), ("K2", "quantity")],
    }


COMPARATORS = {"party": compare_names, "gross_weight": compare_weights,
               "packages": compare_exact, "quantity": compare_exact}


def find_mismatches(job_no: str, direction: str, docs: list[dict]) -> list[dict]:
    """docs: [{"id", "doc_type", "file_name", "fields"}] linked to one job.

    Compares every pair of documents carrying the fields of a check, including
    two copies of the same document type (e.g. text PDF vs scanned copy).
    """
    out = []
    for check, spec in checks_for(direction).items():
        holders = []
        for d in docs:
            for dt, fld in spec:
                if d["doc_type"] == dt and d["fields"].get(fld) not in (None, ""):
                    holders.append((d, fld))
        for (da, fa), (db, fb) in combinations(holders, 2):
            va, vb = da["fields"][fa], db["fields"][fb]
            if check != "party":
                va, vb = Decimal(str(va)), Decimal(str(vb))
            verdict = COMPARATORS[check](va, vb)
            weak = [d for d in (da, db) if d.get("method") == "ocr" and d.get("mean_conf", 1) < OCR_UNCERTAIN_CONF]
            if verdict == "mismatch" and weak:
                verdict = "ocr_uncertain"  # could be a misread: staff must check the original
            elif verdict == "mismatch" and check == "party" and _ocr_lost_words(da, va, db, vb):
                verdict = "ocr_uncertain"  # OCR can drop a word (line split) but never invents one
            if verdict in ("mismatch", "cosmetic", "ocr_uncertain"):
                out.append({"job_no": job_no, "check": check, "verdict": verdict,
                            "doc_a": da["id"], "field_a": fa, "value_a": str(va),
                            "doc_b": db["id"], "field_b": fb, "value_b": str(vb)})
    return out


def _likely_misread(value: str, candidates: set[str], check_ok: bool = True) -> bool:
    return not check_ok or any(fuzz.ratio(value, c) >= 80 for c in candidates)


def check_against_job(job: dict, containers: set[str], doc: dict) -> list[dict]:
    """Document vs job system: B/L number and container list.
    A value that fails its check digit or is one or two characters off the job's
    value on an OCR page is reported as 'ocr_uncertain', not as a mismatch."""
    from app.ingest.normalize import container_check_ok
    out, f = [], doc["fields"]
    weak_doc = doc.get("method") == "ocr" and doc.get("mean_conf", 1) < OCR_UNCERTAIN_CONF
    is_ocr = doc.get("method") == "ocr"
    bl = f.get("bl_no")
    if bl and job.get("bl_no") and bl != job["bl_no"]:
        unsure = weak_doc or (is_ocr and _likely_misread(bl, {job["bl_no"]}))
        out.append({"job_no": job["job_no"], "check": "bl_no", "verdict": "ocr_uncertain" if unsure else "mismatch",
                    "doc_a": doc["id"], "field_a": "bl_no", "value_a": bl, "doc_b": None,
                    "field_b": "job.bl_no", "value_b": job["bl_no"]})
    extra = set(f.get("containers") or []) - containers
    if extra and containers:
        unsure = weak_doc or (is_ocr and all(_likely_misread(c, containers, container_check_ok(c)) for c in extra))
        out.append({"job_no": job["job_no"], "check": "containers",
                    "verdict": "ocr_uncertain" if unsure else "mismatch", "doc_a": doc["id"],
                    "field_a": "containers", "value_a": ", ".join(sorted(extra)), "doc_b": None,
                    "field_b": "job.containers", "value_b": ", ".join(sorted(containers))})
    return out
