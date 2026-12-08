"""Field extraction from classified documents.

OCR returns lines out of reading order on two-column layouts, so values are
found by position: same line after the label, to the right on the same row, or
the nearest line below that overlaps the label horizontally.
Raw values (may contain names) stay local; only masked text goes to a model.
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from rapidfuzz import fuzz

from app.docs.classify import Segment
from app.docs.extract import Line
from app.ingest.normalize import BL_RE, JOB_RE, norm_bl, parse_date, split_containers

FORM_RE = re.compile(r"\bK[12]\s*/\s*\d{2}\s*/\s*[A-Z]{3}\s*/\s*\d{5,8}\b", re.I)
PERMIT_RE = re.compile(r"\bPRM\s?\d{5,7}\b", re.I)
DO_RE = re.compile(r"\bDO\s?\d{5,7}\b")
INVNO_RE = re.compile(r"\b[A-Z]{2}-\d{2}-\d{3,5}\b")
HS_RE = re.compile(r"(?<!\d)\d{8}(?!\d)")
NUM_RE = re.compile(r"\d[\d.,]*\d|\d")


def parse_num(s: str | None) -> Decimal | None:
    """Robust to OCR separator errors: '2.598.34' -> 2598.34, '1,656' -> 1656, '5,291.7' -> 5291.7."""
    if not s:
        return None
    m = NUM_RE.search(s.replace(" ", ""))
    if not m:
        return None
    t = m.group(0)
    seps = [i for i, c in enumerate(t) if c in ".,"]
    if seps:
        last, kinds = seps[-1], {t[i] for i in seps}
        tail = len(t) - last - 1
        if len(kinds) == 1 and tail == 3 and (len(seps) > 1 or t[last] == ","):
            thousands_only = True    # '1,656'  '12.345.678'
        else:
            thousands_only = False   # '364.7'  '5,291.7'  '2.598.34' (OCR)  '4,1625'
        if thousands_only:
            t = re.sub(r"[.,]", "", t)
        else:
            t = re.sub(r"[.,]", "", t[:last]) + "." + t[last + 1:]
    try:
        return Decimal(t)
    except InvalidOperation:
        return None


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9 ]", "", s.upper()).strip()


def _is_label(line: Line, label: str) -> bool:
    a, b = _norm(line.text), _norm(label)
    return a.startswith(b) or (len(a) <= len(b) + 4 and fuzz.ratio(a, b) >= 85)


def find_value(lines: list[Line], label: str, below_only: bool = False) -> str | None:
    for lab in lines:
        if not _is_label(lab, label):
            continue
        # 1. same line: "Status: APPROVED"
        rest = re.split(r"[:]", lab.text, maxsplit=1)
        if not below_only and len(rest) == 2 and rest[1].strip() and _norm(rest[0]).startswith(_norm(label)[:4]):
            return rest[1].strip()
        lx0, ly0, lx1, ly1 = lab.bbox
        h = ly1 - ly0
        # 2. to the right on the same row
        if not below_only:
            right = [l for l in lines if l is not lab and l.bbox[0] > lx1 - 0.01
                     and abs((l.bbox[1] + l.bbox[3]) / 2 - (ly0 + ly1) / 2) < h * 0.6 and l.bbox[0] - lx1 < 0.25
                     and not _looks_like_label(l)]
            if right:
                return min(right, key=lambda l: l.bbox[0]).text
        # 3. nearest below, overlapping horizontally; a value starts below the label's
        #    midline (tolerates slight skew) and above the next label in the same column.
        def same_col(l):
            return min(l.bbox[2], lx1 + 0.15) - max(l.bbox[0], lx0) > 0
        stop = min([l.bbox[1] for l in lines if l is not lab and _looks_like_label(l) and same_col(l)
                    and l.bbox[1] > ly0 + h * 0.4] + [ly1 + 0.06])
        below = [l for l in lines if l is not lab and l.bbox[1] >= ly0 + h * 0.4 and l.bbox[1] < stop
                 and same_col(l) and not _looks_like_label(l)]
        if below:
            return min(below, key=lambda l: (l.bbox[1] - ly1) + abs(l.bbox[0] - lx0) * 0.5).text
    return None


_LABELS = {"SHIPPER", "CONSIGNEE", "NOTIFY PARTY", "PORT OF LOADING", "PORT OF DISCHARGE", "CONTAINER/SEAL",
           "CONTAINER / SEAL", "FREIGHT TERMS", "PACKAGES", "GROSS WEIGHT", "B/L NO.", "VESSEL / VOYAGE",
           "VESSEL/VOYAGE", "DATE OF ISSUE", "SELLER", "BUYER", "INVOICE NO.", "DATE", "INCOTERM",
           "INVOICE REF.", "B/L", "CONTAINER(S)", "DECLARATION NO.", "STATION", "SUBMITTED", "IMPORTER",
           "EXPORTER", "VESSEL / B/L", "CONTAINERS", "HS CODE", "DESCRIPTION", "QUANTITY", "VALUE (CIF MYR)",
           "EXCHANGE RATE", "DUTY / TAX MYR", "DELIVER TO", "D/O NO.", "APPLICANT", "PERMIT / APPLICATION NO."}
_LABELS_N = {_norm(x) for x in _LABELS}


def _looks_like_label(l: Line) -> bool:
    return _norm(l.text) in _LABELS_N


def _column_sum(lines: list[Line], header: str, integer: bool = False) -> Decimal | None:
    """Sum the numbers under a table column header (e.g. 'Qty', 'Cartons')."""
    hdr = [l for l in lines if _norm(l.text) == _norm(header)]
    if not hdr:
        return None
    h = hdr[0]
    cx0, cx1 = h.bbox[0] - 0.03, h.bbox[2] + 0.03
    total, n = Decimal(0), 0
    for l in lines:
        if l.bbox[1] <= h.bbox[3] or "TOTAL" in l.text.upper():
            continue
        cx = (l.bbox[0] + l.bbox[2]) / 2
        if cx0 <= cx <= cx1 and re.fullmatch(r"[\d.,\s]+", l.text):
            t = l.text.strip()
            if integer and re.fullmatch(r"\d{1,3}[.,]\d{3}", t):
                t = re.sub(r"[.,]", "", t)  # OCR '4.422' in a count column = 4422
            v = parse_num(t)
            if v is None or (integer and v != v.to_integral()):
                continue  # unit prices etc. drifting into the column
            total += v; n += 1
    return total if n else None


PKG_RE = re.compile(r"(\d[\d,.]*)\s*(CARTONS?|CTNS?|PALLETS?|PKGS?|PACKAGES|BAGS|DRUMS|CASES|ROLLS|BUNDLES|CRATES|PIECES|PCS)\b", re.I)
NOT_PARTY = re.compile(r"^\s*(contact|tel|attn|phone|fax|email|lot\b|no\.?\s*\d)", re.I)


def _party(lines: list[Line], label: str) -> str | None:
    v = find_value(lines, label, below_only=True)
    return None if v is None or NOT_PARTY.match(v) else v


def _first(rx: re.Pattern, text: str) -> str | None:
    m = rx.search(text)
    return re.sub(r"\s+", "", m.group(0)).upper() if m else None


def extract_fields(seg: Segment) -> dict:
    lines = [l for p in seg.pages for l in p.lines]
    text = seg.text
    f: dict = {"doc_type": seg.doc_type}
    f["containers"] = split_containers(text)
    f["bl_nos"] = sorted({norm_bl(m.group(0)) for m in BL_RE.finditer(text)} - {None})
    f["job_nos"] = sorted({f"{a.upper()}{b}" for a, b in JOB_RE.findall(text)})
    t = seg.doc_type
    if t == "BL":
        f["bl_no"] = norm_bl(find_value(lines, "B/L NO.") or "") or (f["bl_nos"][0] if f["bl_nos"] else None)
        f["vessel_voyage"] = find_value(lines, "VESSEL / VOYAGE")
        f["shipper"] = _party(lines, "SHIPPER")
        f["consignee"] = _party(lines, "CONSIGNEE")
        f["notify"] = _party(lines, "NOTIFY PARTY")
        m = PKG_RE.search(text)
        f["packages"] = parse_num(m.group(1)) if m else None
        f["package_unit"] = m.group(2).upper() if m else None
        f["gross_kg"] = parse_num(find_value(lines, "GROSS WEIGHT"))
        m = re.search(r"Description of goods:\s*(.+)", text, re.I)
        f["goods"] = m.group(1).strip() if m else None
    elif t == "INV":
        f["invoice_no"] = _first(INVNO_RE, text)
        f["seller"] = _party(lines, "SELLER")
        f["buyer"] = _party(lines, "BUYER")
        f["total_qty"] = _column_sum(lines, "Qty", integer=True)
        m = re.search(r"TOTAL\s*\(([A-Z]+)\)\s*:\s*([A-Z]{3})\s*([\d.,]+)", text, re.I)
        f["incoterm"] = m.group(1).upper() if m else None
        f["currency"] = m.group(2).upper() if m else None
        f["total_amount"] = parse_num(m.group(3)) if m else None
    elif t == "PL":
        f["invoice_no"] = _first(INVNO_RE, text)
        f["bl_no"] = f["bl_nos"][0] if f["bl_nos"] else None
        f["consignee"] = _party(lines, "CONSIGNEE")
        m = re.search(r"TOTAL\s*:?\s*([\d.,]+)\s*cartons", text, re.I)
        f["total_cartons"] = parse_num(m.group(1)) if m else _column_sum(lines, "Cartons", integer=True)
        m = re.search(r"Gross\s*([\d.,]+)\s*kg", text, re.I)
        f["gross_kg"] = parse_num(m.group(1)) if m else None
        m = re.search(r"Net\s*([\d.,]+)\s*kg", text, re.I)
        f["net_kg"] = parse_num(m.group(1)) if m else None
    elif t in ("K1", "K2"):
        f["form_no"] = _first(FORM_RE, text)
        f["party"] = _party(lines, "IMPORTER" if t == "K1" else "EXPORTER")
        vb = find_value(lines, "VESSEL / B/L") or ""
        f["bl_no"] = norm_bl(vb) or (f["bl_nos"][0] if f["bl_nos"] else None)
        f["hs_code"] = (HS_RE.findall(find_value(lines, "HS CODE") or "") or HS_RE.findall(text) or [None])[0]
        f["quantity"] = parse_num(find_value(lines, "QUANTITY"))
        f["cif_myr"] = parse_num(find_value(lines, "VALUE (CIF MYR)"))
        f["duty_myr"] = parse_num(find_value(lines, "DUTY / TAX MYR"))
        m = re.search(r"STATUS\s*:\s*(.+)", text, re.I)
        f["status"] = m.group(1).strip() if m else None
    elif t == "PERMIT":
        f["permit_no"] = _first(PERMIT_RE, text)
        m = re.search(r"Status\s*:\s*([A-Z ]+)", text, re.I)
        f["status"] = m.group(1).strip().upper() if m else None
        m = re.search(r"HS\s*(\d{8})", text)
        f["hs_code"] = m.group(1) if m else None
        f["applicant"] = _party(lines, "APPLICANT")
    elif t == "DO":
        f["do_no"] = _first(DO_RE, text)
        f["bl_no"] = f["bl_nos"][0] if f["bl_nos"] else None
        f["deliver_to"] = _party(lines, "DELIVER TO")
        d = find_value(lines, "DATE")
        try:
            f["date"] = parse_date(d) if d else None
        except ValueError:
            f["date"] = None
    return f
