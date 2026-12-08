"""Parsers for the old-style reports, SE16 table downloads and REF_* files.

Each parser returns plain dicts (no DB access) plus a list of data issues,
so they can be tested on their own.
"""
from __future__ import annotations

import csv
import io
import re
from decimal import Decimal
from pathlib import Path

from app.ingest.normalize import (
    clean_text, container_check_ok, norm_bl, norm_container, norm_job,
    parse_amount, parse_date,
)

ENCODING = "cp1252"


def _read(path: Path) -> str:
    return path.read_text(encoding=ENCODING)


def _issue(source: str, ref: str | None, issue: str) -> dict:
    return {"source": source, "ref": ref, "issue": issue}


# --- LEGACY_JOB_LIST.txt (fixed width, paged) -------------------------------
# The column header does not line up with the data; the customer name is a
# fixed 21-character field (truncated), so rows are parsed by pattern.
_JOB_ROW = re.compile(
    r"^(?P<job>(?:IM|EX)\d{6})\s+(?P<t>[IE]) (?P<cust>.{21}) ?(?P<rest>.*?)"
    r"\s*(?P<date>\d{2}\.\d{2}\.\d{4})?\s+(?P<stat>[A-Z]{3})\s*$"
)


def parse_job_list(path: Path) -> tuple[list[dict], list[dict]]:
    rows, issues = [], []
    declared_total = None
    for line in _read(path).splitlines():
        m = re.search(r"\*\*\* TOTAL \*\*\*\s+(\d+) JOBS", line)
        if m:
            declared_total = int(m.group(1))
            continue
        if line[:2] not in ("IM", "EX"):
            continue  # page header, ruler, subtotal or blank
        m = _JOB_ROW.match(line)
        if not m:
            issues.append(_issue("LEGACY_JOB_LIST", line[:8], "unparseable row"))
            continue
        rest = m["rest"].split(None, 1)
        bl = norm_bl(rest[0]) if rest else None
        vessel = (rest[1] if len(rest) > 1 else "") if bl else m["rest"]
        rows.append({
            "job_no": m["job"],
            "direction": "IMPORT" if m["t"] == "I" else "EXPORT",
            "customer_name_raw": m["cust"].strip(),
            "bl_no": bl,
            "vessel": clean_text(vessel),
            "eta_etd": parse_date(m["date"]),
            "status": m["stat"],
        })
    if declared_total is not None and declared_total != len(rows):
        issues.append(_issue("LEGACY_JOB_LIST", None,
                             f"report total {declared_total} != parsed {len(rows)}"))
    return rows, issues


# --- LEGACY_CONTAINER_LIST.csv ----------------------------------------------
def parse_container_list(path: Path) -> tuple[list[dict], list[dict]]:
    rows, issues = [], []
    for rec in csv.reader(io.StringIO(_read(path)), delimiter=";"):
        if len(rec) < 9 or not norm_job(rec[0]) or rec[0].strip().upper() == "JOB":
            continue
        job, raw = norm_job(rec[0]), rec[1].strip()
        cntr = norm_container(raw)
        if not cntr:
            issues.append(_issue("LEGACY_CONTAINER_LIST", job, f"bad container no {raw!r}"))
            continue
        ok = container_check_ok(cntr)
        if not ok:
            issues.append(_issue("LEGACY_CONTAINER_LIST", cntr, "ISO 6346 check digit fails"))
        rows.append({
            "job_no": job, "container_no": cntr, "container_raw": raw,
            "check_digit_ok": ok, "size_ft": int(rec[2]) if rec[2].strip() else None,
            "type": rec[3].strip() or None, "seal_no": rec[4].strip() or None,
            "discharge_date": parse_date(rec[5]), "gate_out_date": parse_date(rec[6]),
            "gate_in_date": parse_date(rec[7]), "empty_return_date": parse_date(rec[8]),
        })
    return rows, issues


# --- LEGACY_CHARGES.csv -----------------------------------------------------
def parse_charges(path: Path) -> tuple[list[dict], list[dict]]:
    rows, issues, totals = [], [], {}
    for rec in csv.reader(io.StringIO(_read(path)), delimiter=";"):
        if not rec or not rec[0].strip() or rec[0] == "JOB":
            continue
        if rec[0].startswith("TOTAL"):
            totals[norm_job(rec[0])] = parse_amount(rec[5])
            continue
        job = norm_job(rec[0])
        if not job:
            issues.append(_issue("LEGACY_CHARGES", None, f"unrecognised line {rec[:3]}"))
            continue
        amount, rate = parse_amount(rec[5]), parse_amount(rec[6]) or 1
        rows.append({
            "job_no": job, "line_no": int(rec[1]), "code": rec[2].strip(),
            "description": clean_text(rec[3]), "currency": rec[4].strip(),
            "amount": amount, "rate": rate, "amount_myr": (amount * rate).quantize(amount),
            "invoice_no": rec[7].strip() or None, "posted_date": parse_date(rec[8]),
        })
    # Cross-check report totals against parsed lines (MYR).
    for job, total in totals.items():
        s = sum(r["amount_myr"] for r in rows if r["job_no"] == job)
        if total is not None and abs(s - total) > 1:
            issues.append(_issue("LEGACY_CHARGES", job, f"report total {total} != sum {s}"))
    return rows, issues


# --- SE16_*.txt (tab separated table downloads) ------------------------------
def parse_se16(path: Path) -> tuple[list[dict], list[dict]]:
    lines = _read(path).splitlines()
    issues, hits = [], None
    for i, line in enumerate(lines):
        m = re.match(r"Number of hits:\s*(\d+)", line)
        if m:
            hits = int(m.group(1))
        if "\t" in line:
            header = [h.strip() for h in line.split("\t")]
            data = lines[i + 1:]
            break
    else:
        raise ValueError(f"No header found in {path.name}")
    rows = []
    for line in data:
        if not line.strip():
            continue
        vals = line.split("\t")
        vals += [""] * (len(header) - len(vals))
        rows.append({h: (v.strip() or None) for h, v in zip(header, vals)})
    if hits is not None and hits != len(rows):
        issues.append(_issue(path.stem, None, f"declared {hits} hits, parsed {len(rows)}"))
    return rows, issues


def map_customs(rows: list[dict]) -> list[dict]:
    return [{
        "job_no": norm_job(r["JOBNO"]), "form_type": r["FORMTYPE"], "form_no": r["FORMNO"],
        "submit_date": parse_date(r["SUBMITDT"]), "status": r["CUSSTATUS"],
        "approval_date": parse_date(r["APPRDT"]), "hs_code": r["HSCODE"],
        "cif_myr": _dec(r["CIFMYR"]), "duty_myr": _dec(r["DUTYMYR"]),
    } for r in rows]


def _dec(raw: str | None) -> Decimal | None:
    """SE16 numbers use a dot decimal separator."""
    return Decimal(raw) if raw else None


def map_permits(rows: list[dict]) -> list[dict]:
    return [{
        "job_no": norm_job(r["JOBNO"]), "permit_type": r["PRMTYPE"], "permit_no": r["PRMNO"],
        "applied_date": parse_date(r["APPLDT"]), "approved_date": parse_date(r["APPRDT"]),
        "status": r["STATUS"],
    } for r in rows]


def map_parties(rows: list[dict]) -> list[dict]:
    """Party master: contains personal data (NRIC, contact, phone, email)."""
    return [{
        "party_id": r["PARTYID"], "name": clean_text(r["NAME"]), "party_type": r["PTYPE"],
        "country": r["COUNTRY"], "address": r["ADDR"], "reg_no": r["REGNO"],
        "nric": r["NRIC"], "contact_name": r["CONTACT"], "phone": r["PHONE"], "email": r["EMAIL"],
    } for r in rows]


# --- REF_*.csv ----------------------------------------------------------------
def _ref_rows(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def parse_ref_tariffs(path: Path) -> tuple[list[dict], dict | None]:
    """Carrier free time/tariff rows, plus the free-text storage rule line."""
    rows, storage = [], None
    for r in _ref_rows(path):
        if r.get("carrier") and r.get("tier_days"):
            rows.append({
                "carrier_code": r["carrier_code"], "carrier": r["carrier"],
                "import_combined_free_days": int(r["import_combined_free_days"]),
                "export_empty_detention_free_days": int(r["export_empty_detention_free_days"]),
                "tier_days": None if r["tier_days"] == "thereafter" else int(r["tier_days"]),
                "rate_20ft": parse_amount(r["rate_20ft_RM_per_day"]),
                "rate_40ft": parse_amount(r["rate_40ft_RM_per_day"]),
                "valid_from": parse_date(r["valid_from"]),
            })
            continue
        line = r["carrier_code"] or ""
        m = re.search(r"after (\d+) free days\).*?20ft RM(\d+)/day, 40ft RM(\d+)/day", line)
        if m:
            storage = {"rule": "rolled_export_port_storage", "source_text": line,
                       "free_days": int(m[1]), "rate_20ft": int(m[2]), "rate_40ft": int(m[3])}
    return rows, storage


def parse_ref_hs(path: Path) -> list[dict]:
    return [{"hs_code": r["hs_code"], "description": r["description"],
             "direction": r["direction"], "permit_required": r["permit_or_approval_needed"] or None}
            for r in _ref_rows(path)]


def parse_ref_terminals(path: Path) -> list[dict]:
    return [{"code": r["code"], "name": r["terminal"]} for r in _ref_rows(path)]
