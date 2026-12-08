"""Parser for Ops_Tracker.xlsx: several sheets, each with its own header layout."""
from __future__ import annotations

import re
from pathlib import Path

import openpyxl

from app.ingest.normalize import clean_text, norm_bl, norm_job, parse_date, split_containers

# Header synonyms (lower-cased, trailing dots removed) -> canonical field.
HEADER_MAP = {
    "job": "job", "job no": "job",
    "customer": "customer", "shipper": "customer", "consignee": "customer", "company": "customer",
    "bl": "bl", "b/l no": "bl", "booking/bl": "bl",
    "container": "containers", "cntr no": "containers", "cont #": "containers",
    "eta": "eta", "etd": "eta", "arrival": "eta", "eta pkl": "eta",
    "cut-off": "cutoff",
    "status": "status",
    "remarks": "remarks", "remark": "remarks", "notes": "remarks",
    "status / remarks": "status_remarks",
    "pic": "pic", "handler": "pic", "staff": "pic",
    "cust contact": "cust_contact",
}
STATUS_WORDS = ("closed", "open", "hold")


def _key(cell) -> str:
    return re.sub(r"\s+", " ", str(cell or "")).strip().lower().rstrip(".")


def _sheet_year(title: str, default: int) -> int:
    m = re.search(r"\b(\d{2})\b", title)
    return 2000 + int(m.group(1)) if m else default


def parse_tracker(path: Path, default_year: int) -> tuple[list[dict], list[dict]]:
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    rows, issues = [], []
    for ws in wb.worksheets:
        year = _sheet_year(ws.title, default_year)
        cols = None
        for r_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if cols is None:
                if any(_key(c) in ("job", "job no") for c in row):
                    cols = {i: HEADER_MAP[_key(c)] for i, c in enumerate(row) if _key(c) in HEADER_MAP}
                    unknown = [c for c in row if c and _key(c) not in HEADER_MAP]
                    if unknown:
                        issues.append({"source": f"Ops_Tracker/{ws.title}", "ref": None,
                                       "issue": f"unmapped columns {unknown}"})
                continue
            if not any(row):
                continue
            rec = {f: row[i] for i, f in cols.items() if i < len(row)}
            if "status_remarks" in rec:
                text = clean_text(rec.pop("status_remarks")) or ""
                head, _, tail = text.partition(" - ")
                if head.lower() in STATUS_WORDS:
                    rec["status"], rec["remarks"] = head, tail or None
                else:
                    rec["status"], rec["remarks"] = None, text or None
            eta_raw = rec.get("eta")
            try:
                eta = parse_date(eta_raw, default_year=year)
            except ValueError:
                eta = None
                issues.append({"source": f"Ops_Tracker/{ws.title}", "ref": str(rec.get("job")),
                               "issue": f"unparseable date {eta_raw!r}"})
            cutoff = None
            if rec.get("cutoff"):
                try:
                    cutoff = parse_date(rec["cutoff"], default_year=eta.year if eta else year)
                except ValueError:
                    pass
            rows.append({
                "sheet": ws.title, "row_no": r_idx,
                "job_no": norm_job(rec.get("job")),
                "customer_name": clean_text(rec.get("customer")),
                "bl_no": norm_bl(rec.get("bl")),
                "containers": split_containers(rec.get("containers")),
                "eta_etd": eta, "eta_raw": clean_text(eta_raw),
                "cutoff_date": cutoff,
                "status": clean_text(rec.get("status")),
                "remarks": clean_text(rec.get("remarks")),
                "pic": clean_text(rec.get("pic")),
                "cust_contact": clean_text(rec.get("cust_contact")),
            })
        if cols is None:
            issues.append({"source": f"Ops_Tracker/{ws.title}", "ref": None, "issue": "no header row"})
    wb.close()
    return rows, issues
