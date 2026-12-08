"""Chunk procedures and closed cases into numbered sections with page numbers.

Procedures: one chunk per top-level section ("3. Actions: pending permit") with its
subsections (3.1, 3.2 ...), so a citation can name document, version, section and page.
Closed cases: one chunk per section (1. Customer question ... 6. Reply sent and lesson),
plus case-quality labels (incomplete / bad practice) so they are never used as rules.
All text is masked before it leaves this module (masking happens in index.py).
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

import pymupdf

FOOTER_RE = re.compile(r"Selat Bestari Logistics \||Fictional document|^Page \d+ of \d+$")
SECTION_RE = re.compile(r"^(\d{1,2})\.\s+(\S.*)$")          # "3. Actions: pending permit"
SUBSECTION_RE = re.compile(r"^\d{1,2}\.\d{1,2}\s")            # "3.2 Tell the customer ..."
INCOMPLETE_RE = re.compile(r"outcome not recorded|TBC - handler left|not recorded", re.I)
BAD_PRACTICE_RE = re.compile(r"supervisor note: do not repeat", re.I)


@dataclass
class Chunk:
    id: str
    kind: str                 # procedure | case
    doc_code: str             # SOP-IMP-04 / CC-2025-050
    title: str
    version: str | None
    status: str               # Current | Superseded | Closed case
    file: str
    section: str              # "3"
    section_title: str
    page: int                 # 1-based page where the section starts
    pages: list[int] = field(default_factory=list)
    text: str = ""
    meta: dict = field(default_factory=dict)


def _lines(pdf: Path) -> list[tuple[int, str]]:
    out = []
    with pymupdf.open(pdf) as doc:
        for pno, page in enumerate(doc, start=1):
            for line in page.get_text().splitlines():
                line = line.strip()
                if line and not FOOTER_RE.search(line):
                    out.append((pno, line))
    return out


def _sections(lines: list[tuple[int, str]]) -> tuple[list[str], list[dict]]:
    """Split into (preamble lines, [{num, title, pages, lines}]). Wrapped lines are joined."""
    pre, secs = [], []
    for pno, line in lines:
        m = SECTION_RE.match(line)
        if m and not SUBSECTION_RE.match(line):
            secs.append({"num": m.group(1), "title": m.group(2).strip(), "pages": [pno], "lines": []})
            continue
        if not secs:
            pre.append(line)
            continue
        s = secs[-1]
        if pno not in s["pages"]:
            s["pages"].append(pno)
        if s["lines"] and not SUBSECTION_RE.match(line) and not s["lines"][-1].endswith((".", ":")) and len(s["title"]) > 0:
            s["lines"][-1] += " " + line          # continuation of a wrapped line
        else:
            s["lines"].append(line)
    return pre, secs


def procedure_chunks(rows: list) -> list[Chunk]:
    """rows: ProcedureDoc records (DB register incl. admin uploads)."""
    out = []
    for p in rows:
        r = {"doc_code": p.doc_code, "version": p.version, "title": p.title, "status": p.status,
             "file": p.file, "effective_date": p.effective_date}
        pdf = Path(p.path)
        if not pdf.exists():
            continue
        _, secs = _sections(_lines(pdf))
        for s in secs:
            body = "\n".join(s["lines"])
            out.append(Chunk(
                id=f"{r['doc_code']}_v{r['version']}_s{s['num']}", kind="procedure", doc_code=r["doc_code"],
                title=r["title"], version=r["version"], status=r["status"], file=r["file"],
                section=s["num"], section_title=s["title"], page=s["pages"][0], pages=s["pages"],
                text=f"{r['doc_code']} v{r['version']} {r['title']}\n{s['num']}. {s['title']}\n{body}",
                meta={"effective_date": r["effective_date"]}))
    return out


def case_chunks(folder: Path) -> list[Chunk]:
    idx = folder / "CASE_INDEX.csv"
    out = []
    with idx.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            pdf = folder / r["file"]
            if not pdf.exists():
                continue
            lines = _lines(pdf)
            _, secs = _sections(lines)
            full = "\n".join(l for _, l in lines)
            quality = []
            if INCOMPLETE_RE.search(full):
                quality.append("incomplete")
            if BAD_PRACTICE_RE.search(full):
                quality.append("bad_practice")
            for s in secs:
                body = "\n".join(s["lines"])
                out.append(Chunk(
                    id=f"{r['case_id']}_s{s['num']}", kind="case", doc_code=r["case_id"],
                    title=f"Closed case {r['case_id']}", version=None, status="Closed case", file=r["file"],
                    section=s["num"], section_title=s["title"], page=s["pages"][0], pages=s["pages"],
                    text=f"Closed case {r['case_id']} ({r['direction'].lower()}, {r['carrier']})\n{s['num']}. {s['title']}\n{body}",
                    meta={"direction": r["direction"], "carrier": r["carrier"], "closed_date": r["closed_date"],
                          "quality": ",".join(quality) or "ok"}))
    return out
