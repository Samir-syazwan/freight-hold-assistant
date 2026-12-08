"""Page classification and bundle splitting.

A page whose top area carries a document title starts a new document; an
untitled page continues the previous one. ID-card copies are detected from
their text (and NRIC pattern) so they can be quarantined.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from app.docs.extract import PageText

# (doc_type, title patterns). Checked in order; fuzzy to tolerate OCR noise.
TITLES: list[tuple[str, list[str]]] = [
    ("K1", ["CUSTOMS DECLARATION FORM K1", "BORANG K1"]),
    ("K2", ["CUSTOMS DECLARATION FORM K2", "BORANG K2"]),
    ("BL", ["BILL OF LADING"]),
    ("INV", ["COMMERCIAL INVOICE"]),
    ("PL", ["PACKING LIST"]),
    ("DO", ["DELIVERY ORDER"]),
    ("PERMIT", ["PERMIT APPLICATION", "PERMIT"]),
]
ID_WORDS = ("MYKAD", "KAD PENGENALAN", "IDENTITY CARD", "WARGANEGARA", "IDENTITI")
NRIC_RE = re.compile(r"\b\d{6}-?\d{2}-?\d{4}\b")
TOP_AREA = 0.30  # titles are in the top 30% of the page


@dataclass
class Segment:
    doc_type: str
    pages: list[PageText] = field(default_factory=list)
    title_score: float = 0.0

    @property
    def text(self) -> str:
        return "\n".join(p.text for p in self.pages)


def is_id_card(page: PageText) -> bool:
    up = page.text.upper()
    hits = sum(w in up for w in ID_WORDS)
    return hits >= 1 and (hits >= 2 or bool(NRIC_RE.search(page.text)))


def classify_page(page: PageText) -> tuple[str | None, float]:
    """Return (doc_type or None if no title, score)."""
    if is_id_card(page):
        return "ID_CARD", 100.0
    top = [l.text.upper() for l in page.lines if l.bbox[1] <= TOP_AREA][:8]
    best: tuple[str | None, float] = (None, 0.0)
    for doc_type, pats in TITLES:
        for pat in pats:
            for line in top:
                s = 100.0 if pat in line else fuzz.partial_ratio(pat, line) if len(line) >= len(pat) * 0.6 else 0
                if s > best[1]:
                    best = (doc_type, s)
    if best[1] >= 85:
        return best
    up = " ".join(top)
    if "NOTICE" in up or "PEMBERITAHUAN" in up:
        return "NOTICE", 90.0
    return None, best[1]


def split_document(pages: list[PageText]) -> list[Segment]:
    segs: list[Segment] = []
    for p in pages:
        dtype, score = classify_page(p)
        if dtype is None and segs:
            segs[-1].pages.append(p)  # continuation page
        else:
            segs.append(Segment(dtype or "UNKNOWN", [p], score))
    return segs
