"""Normalisers for identifiers, numbers and dates found in the legacy exports."""
from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

# --- Identifiers -----------------------------------------------------------
JOB_RE = re.compile(r"\b(IM|EX)\s?(\d{6})\b", re.I)
BL_RE = re.compile(r"\b([A-Z]{4})(\d{8})\b", re.I)
# ISO 6346: 3-letter owner + U/J/Z category, 6 digits serial, 1 check digit;
# legacy files mix spaces, hyphens and lower case.
CNTR_RE = re.compile(r"\b([A-Z]{3}[UJZ])[\s-]?(\d{6})[\s-]?(\d)\b", re.I)

_ISO_LETTERS = {}
_v = 10
for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    if _v % 11 == 0:
        _v += 1
    _ISO_LETTERS[_c] = _v
    _v += 1


def norm_job(raw: str | None) -> str | None:
    if not raw:
        return None
    m = JOB_RE.search(str(raw))
    return f"{m.group(1).upper()}{m.group(2)}" if m else None


def norm_bl(raw: str | None) -> str | None:
    if not raw:
        return None
    m = BL_RE.search(str(raw).strip())
    return f"{m.group(1).upper()}{m.group(2)}" if m else None


def norm_container(raw: str | None) -> str | None:
    if not raw:
        return None
    m = CNTR_RE.search(str(raw).strip())
    return f"{m.group(1).upper()}{m.group(2)}{m.group(3)}" if m else None


def container_check_ok(cntr: str) -> bool:
    """Validate the ISO 6346 check digit of a normalised container number."""
    if not cntr or len(cntr) != 11:
        return False
    total = sum(
        (_ISO_LETTERS[ch] if ch.isalpha() else int(ch)) * (2**i)
        for i, ch in enumerate(cntr[:10])
    )
    return (total % 11) % 10 == int(cntr[10])


def split_containers(raw: str | None) -> list[str]:
    """All container numbers in a free-text cell such as 'XQZU4858728, TZWU 728617 2'."""
    if not raw:
        return []
    seen: list[str] = []
    for m in CNTR_RE.finditer(str(raw)):
        c = f"{m.group(1).upper()}{m.group(2)}{m.group(3)}"
        if c not in seen:
            seen.append(c)
    return seen


def find_refs(text: str | None) -> dict[str, list[str]]:
    """Extract job, B/L and container references from free text."""
    text = text or ""
    jobs = sorted({f"{a.upper()}{b}" for a, b in JOB_RE.findall(text)})
    cntrs = split_containers(text)
    bls = sorted({f"{a.upper()}{b}" for a, b in BL_RE.findall(text)})
    return {"job": jobs, "bl": bls, "container": cntrs}


# --- Numbers ---------------------------------------------------------------
def parse_amount(raw: str | None) -> Decimal | None:
    """'1.320,00' -> 1320.00 ; '830,00-' -> -830.00 ; '4,1625' -> 4.1625."""
    if raw is None:
        return None
    s = str(raw).strip().replace(" ", "")
    if not s:
        return None
    neg = s.endswith("-") or s.startswith("-")
    s = s.strip("-")
    s = s.replace(".", "").replace(",", ".")
    try:
        val = Decimal(s)
    except InvalidOperation:
        raise ValueError(f"Unparseable amount: {raw!r}")
    return -val if neg else val


# --- Dates -----------------------------------------------------------------
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(raw, default_year: int | None = None) -> date | None:
    """Parse the date styles used across the exports.

    Handles datetime objects, dd.mm.yyyy, dd.mm.yy, dd/mm/yyyy, yyyy-mm-dd,
    '16-Aug' and 'dd/mm' (the last two need default_year).
    Returns None for blanks; raises ValueError for anything unrecognised.
    """
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    s = str(raw).strip()
    if not s:
        return None
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{2}|\d{4})", s)
    if m:
        y = int(m[3])
        return date(y + 2000 if y < 100 else y, int(m[2]), int(m[1]))
    m = re.fullmatch(r"(\d{1,2})[-\s]([A-Za-z]{3})[A-Za-z]*", s)
    if m and default_year and m[2].lower() in _MONTHS:
        return date(default_year, _MONTHS[m[2].lower()], int(m[1]))
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})", s)
    if m and default_year:
        return date(default_year, int(m[2]), int(m[1]))
    raise ValueError(f"Unparseable date: {raw!r}")


def clean_text(raw) -> str | None:
    if raw is None:
        return None
    s = re.sub(r"\s+", " ", str(raw)).strip()
    return s or None
