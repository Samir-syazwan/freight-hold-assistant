"""Guardrails on model output before a draft is shown to a reviewer (POL-02 s3).

Rejects: bad structure, citations to facts that do not exist, numbers / dates / references
that are not in the facts (hallucinated amounts or causes), promises of dates, waivers or
refunds, placeholders not in the facts, personal data patterns, other job references.
"""
from __future__ import annotations

import re

from app.ingest.normalize import find_refs
from app.privacy.masker import EMAIL_RE, NRIC_RE, PHONE_RE
from app.privacy.vault import TOKEN_RE

PROMISE_RE = re.compile(
    r"\bwaive|\bwaiver|refund|pengecualian|bayar balik|guarantee|we promise|janji|"
    r"will be (released|delivered|shipped|cleared) (on|by)|akan (dilepaskan|dihantar) pada", re.I)
NUM_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
KEY_RE = re.compile(r"\d{4}-\d{2}-\d{2}|\d[\d,]*\.\d{2}")   # dates and money amounts


def _nums(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in NUM_RE.findall(text)}


# Capitalised words a reply may use without them appearing in the facts.
COMMON_CAPS = set("""Hello Hi Dear Good Morning Afternoon Evening Thank Thanks Regards Please Kindly We Our You Your The This
That It If For To And Unfortunately However Currently Regarding As Once Since Under Of Sorry Best Selat Bestari Logistics
Salam Assalamualaikum Selamat Pagi Petang Terima Kasih Kami Anda Sila Mohon Harap Untuk Bagi Dengan Berkenaan Mengenai
Ini Itu Penghantaran Kontena Container Shipment Customs Kastam Jabatan Diraja Malaysia Port Klang RM MYR D&D Hormat Yang Encik Puan Tuan""".split())
WORD_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z&'-]*(?![A-Za-z0-9])")   # skips IDs like XQZU4280054


def _unsupported_names(reply: str, fact_text: str) -> set[str]:
    """Capitalised words (not at sentence start) that appear nowhere in the facts: likely invented."""
    fact_words = {w.lower() for w in WORD_RE.findall(fact_text)}
    out = set()
    for sent in re.split(r"(?<=[.!?:])\s+|\n+", TOKEN_RE.sub(" ", reply)):
        for w in WORD_RE.findall(sent)[1:]:
            if w[0].isupper() and w not in COMMON_CAPS and w.lower() not in fact_words:
                out.add(w)
    return out


def validate(out: dict, facts: list[dict], allowed_refs: set[str]) -> list[str]:
    errs = []
    reply = out.get("reply") if isinstance(out, dict) else None
    used = out.get("used_facts") if isinstance(out, dict) else None
    if not isinstance(reply, str) or not isinstance(used, list):
        return ["output does not match the schema"]
    if not 40 <= len(reply) <= 1500:
        errs.append("reply length out of range")
    ids = {f["id"] for f in facts}
    if not used or not set(used) <= ids:
        errs.append(f"used_facts must be a non-empty subset of {sorted(ids)}")
    def covered(f):
        """Listed as used, or its exact amounts / dates appear in the reply."""
        if f["id"] in (used or []):
            return True
        keys = {k.replace(",", "") for k in KEY_RE.findall(f["text"])}
        return bool(keys) and bool(keys & {k.replace(",", "") for k in KEY_RE.findall(reply)})
    missing = [f["id"] for f in facts if f.get("required") and not covered(f)]
    if missing:
        errs.append(f"the reply must answer the question using fact(s) {missing}")
    fact_text = " ".join(f["text"] for f in facts)
    extra = _nums(reply) - _nums(fact_text) - _nums(" ".join(allowed_refs))
    if extra:
        errs.append(f"numbers not found in the facts: {sorted(extra)[:5]}")
    names = _unsupported_names(reply, fact_text)
    if names:
        errs.append(f"names or terms not found in the facts: {sorted(names)[:5]}")
    if PROMISE_RE.search(reply):
        errs.append("contains a promise of a date, waiver or refund")
    reply_tokens = {m.group(0) for m in TOKEN_RE.finditer(reply)}
    fact_tokens = {m.group(0) for m in TOKEN_RE.finditer(fact_text)}
    if reply_tokens - fact_tokens:
        errs.append("contains placeholders that are not in the facts")
    if EMAIL_RE.search(reply) or PHONE_RE.search(reply) or NRIC_RE.search(reply):
        errs.append("contains personal data patterns")
    refs = find_refs(reply)
    other = (set(refs["job"]) | set(refs["bl"]) | set(refs["container"])) - allowed_refs
    if other:
        errs.append(f"mentions references that do not belong to this shipment: {sorted(other)}")
    return errs
