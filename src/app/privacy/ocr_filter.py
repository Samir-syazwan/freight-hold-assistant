"""Default-deny filter for OCR text.

Garbled OCR ('Bukit Mavas sde tnd') defeats dictionary masking, so OCR lines are
only passed on when every word is known business vocabulary (or the line is
numbers / identifiers / vault tokens). Anything else becomes [UNREADABLE].

Vocabulary = words from already-masked clean text (text-layer PDFs, emails,
REF files), minus every word of any known person name, sole-proprietor name or
specific address. So a word can only be in the vocabulary if it is not personal.
"""
from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as M
from app.privacy.dictionary import known_pii_values
from app.privacy.masker import Masker
from app.privacy.vault import TOKEN_RE

WORD_RE = re.compile(r"[A-Za-z]{3,}")
ALNUM_ID_RE = re.compile(r"\b(?=[A-Za-z]*\d)(?=\d*[A-Za-z])[A-Za-z0-9]{6,}\b")
# Garbled phone numbers: digit groups separated by spaces/hyphens/'=' (amounts use , and .)
# (letters O/o/I/l/S/s are common OCR misreads of digits); at least 7 digits overall.
_FUZZY_PHONE = re.compile(r"(?<![\w.,/])[+=]?\d{1,4}(?:[ =.-]+[\dOoIlSs]{2,4}){2,4}(?![\w,/]|\.\d)")


def _phone_like(s: str) -> bool:
    """Phone grouping: >=7 digits, last group 4 chars, previous group 3-4 chars.
    Rejects dates (06-07-2026), amounts (12.345.67) and refs (81-26-4495)."""
    groups = [g for g in re.split(r"[ =.+-]+", s) if g]
    return (sum(c.isdigit() for c in s) >= 7 and len(groups) >= 3
            and len(groups[-1]) == 4 and len(groups[-2]) in (3, 4))


class _FuzzyPhone:
    @staticmethod
    def sub(repl: str, s: str) -> str:
        return _FUZZY_PHONE.sub(lambda m: repl if _phone_like(m.group(0)) else m.group(0), s)


FUZZY_PHONE_RE = _FuzzyPhone()
UNREADABLE = "[UNREADABLE]"
CORPORATE = re.compile(r"\b(sdn|bhd|berhad|ltd|limited|gmbh|co|inc|pte|llc|plc|corp|pt)\b", re.I)
GENERIC_ADDRESS = {"jalan", "lot", "road", "industrial", "malaysia", "street", "taman", "persiaran",
                   "lorong", "kawasan", "perindustrian", "seksyen", "port"}


# Domain words that may not occur in the clean corpus (notices, stamps, forms).
DOMAIN_WORDS = """
notice release hold held reason prepaid collect freight ocean settled surrendered surrender original
issued officer received stamp date ref reference container containers seal vessel voyage port loading
discharge consignee shipper notify party packages gross weight net cartons pallets description goods
invoice packing list bill lading delivery order haulier driver vehicle signature signed approved pending
rejected query customs declaration form station submitted importer exporter declarant licensed agent
licence license value exchange rate duty tax status released permit application applicant demurrage
detention storage terminal gate empty return free time days charges amount total quantity unit units
copy negotiable non measurement said contain load stow count country origin payment terms bank days
incoterm buyer seller contact tel attn examination inspection valuation classification code missing
document documents mismatch amended amendment correction cutoff cut off rolled booking shortage vgm
""".split()


def build_vocabulary(db: Session, masker: Masker) -> set[str]:
    vocab: set[str] = set(DOMAIN_WORDS)

    def add(text: str | None):
        if text:
            vocab.update(w.lower() for w in WORD_RE.findall(TOKEN_RE.sub(" ", text)))

    for d in db.scalars(select(M.DocumentPage).where(M.DocumentPage.method == "text")):
        add(masker.mask("\n".join(l["text"] for l in d.page_json["lines"])).text)
    for e in db.scalars(select(M.Email)):
        add(masker.mask(e.subject + "\n" + e.body).text)
    for h in db.scalars(select(M.RefHsCode)):
        add(h.description); add(h.permit_required)
    for t in db.scalars(select(M.RefCarrierTariff)):
        add(t.carrier)
    for j in db.scalars(select(M.Job)):
        add(j.vessel)
    # Company procedures and closed cases (text layer), masked first.
    import pymupdf
    from app.config import get_settings
    cf = get_settings().company_files_dir
    for pdf in list((cf / "procedures").glob("*.pdf")) + list((cf / "closed_cases").glob("*.pdf")):
        try:
            with pymupdf.open(pdf) as doc:
                add(masker.mask("\n".join(p.get_text() for p in doc)).text)
        except Exception:
            continue

    known = known_pii_values(db)
    banned: set[str] = set()
    for n in known["PERSON"]:
        banned.update(w.lower() for w in WORD_RE.findall(n))
    for a in known["ADDRESS"]:
        banned.update(w.lower() for w in WORD_RE.findall(a) if w.lower() not in GENERIC_ADDRESS)
    for o in known["ORG"]:
        if not CORPORATE.search(o) or "enterprise" in o.lower():  # sole proprietorship
            banned.update(w.lower() for w in WORD_RE.findall(o) if w.lower() != "enterprise")
    return vocab - banned


def filter_ocr_text(masked: str, vocab: set[str]) -> tuple[str, int, int]:
    """Input: OCR text already run through Masker.mask(fuzzy=True).
    Returns (filtered text, lines kept, lines suppressed)."""
    out, kept, dropped = [], 0, 0
    for line in masked.split("\n"):
        line = FUZZY_PHONE_RE.sub("[PHONE_UNVERIFIED]", line)
        plain = TOKEN_RE.sub(" ", line).replace("[PHONE_UNVERIFIED]", " ").replace(UNREADABLE, " ")
        plain = ALNUM_ID_RE.sub(" ", plain)  # identifiers like PLCN26188348 are not words
        words = WORD_RE.findall(plain)
        if all(w.lower() in vocab for w in words):
            out.append(line); kept += 1
        else:
            dropped += 1
            if not out or out[-1] != UNREADABLE:
                out.append(UNREADABLE)
    return "\n".join(out), kept, dropped
