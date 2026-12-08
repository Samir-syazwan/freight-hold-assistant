"""Full (re)load of all exports into PostgreSQL.

Usage:  python -m app.ingest.run      (from src/, or with --app-dir semantics via PYTHONPATH=src)

Idempotent: all ingestion tables are truncated and reloaded in one transaction.
Output is counts only - no personal data is printed.
"""
from __future__ import annotations

import logging
from collections import Counter

from sqlalchemy import insert, text

from app import models as M
from app.config import get_settings
from app.db import SessionLocal, init_db
from app.ingest import legacy as L
from app.ingest.emails import parse_emails
from app.ingest.link import check_tracker, link_emails, match_parties
from app.ingest.tracker import parse_tracker

log = logging.getLogger("ingest")

INGEST_TABLES = [
    "email_links", "emails", "tracker_entries", "charges", "containers",
    "customs_declarations", "permits", "jobs", "parties", "ref_carrier_tariffs",
    "ref_storage_rules", "ref_hs_codes", "ref_terminals", "data_issues",
]


def collect() -> dict:
    """Parse and link every source. Returns rows per table plus issues."""
    s = get_settings()
    ex = s.exports_dir
    issues: list[dict] = []

    jobs, i = L.parse_job_list(ex / "LEGACY_JOB_LIST.txt"); issues += i
    containers, i = L.parse_container_list(ex / "LEGACY_CONTAINER_LIST.csv"); issues += i
    charges, i = L.parse_charges(ex / "LEGACY_CHARGES.csv"); issues += i
    raw, i = L.parse_se16(ex / "SE16_CUSREF.txt"); issues += i; customs = L.map_customs(raw)
    raw, i = L.parse_se16(ex / "SE16_PRMMST.txt"); issues += i; permits = L.map_permits(raw)
    raw, i = L.parse_se16(ex / "SE16_PTYMST.txt"); issues += i; parties = L.map_parties(raw)
    tariffs, storage = L.parse_ref_tariffs(ex / "REF_carrier_free_time_and_tariff.csv")
    hs = L.parse_ref_hs(ex / "REF_hs_codes_and_permits.csv")
    terminals = L.parse_ref_terminals(ex / "REF_terminals.csv")
    tracker, i = parse_tracker(ex / "Ops_Tracker.xlsx", s.scenario_today.year); issues += i
    emails, i = parse_emails(ex / "emails"); issues += i

    # Carrier = B/L prefix when it is a known carrier code (assumption, see PROGRESS.md).
    carriers = {t["carrier_code"] for t in tariffs}
    for j in jobs:
        prefix = (j["bl_no"] or "")[:4]
        j["carrier_code"] = prefix if prefix in carriers else None
        if not j["carrier_code"]:
            issues.append({"source": "link/carrier", "ref": j["job_no"], "issue": "unknown carrier"})

    issues += match_parties(jobs, parties, tracker)
    issues += check_tracker(tracker, jobs, containers)
    links, i = link_emails(emails, jobs, containers); issues += i

    job_set = {j["job_no"] for j in jobs}
    for name, rows in (("charges", charges), ("customs", customs), ("permits", permits)):
        for r in rows:
            if r["job_no"] not in job_set:
                issues.append({"source": name, "ref": r["job_no"], "issue": "job not in job system"})
    charges = [r for r in charges if r["job_no"] in job_set]
    customs = [r for r in customs if r["job_no"] in job_set]
    permits = [r for r in permits if r["job_no"] in job_set]

    return dict(jobs=jobs, containers=containers, charges=charges, customs=customs,
                permits=permits, parties=parties, tariffs=tariffs,
                storage=[storage] if storage else [], hs=hs, terminals=terminals,
                tracker=tracker, emails=emails, links=links, issues=issues)


def load(data: dict) -> dict:
    init_db()
    with SessionLocal.begin() as db:
        db.execute(text(f"TRUNCATE {', '.join(INGEST_TABLES)} RESTART IDENTITY CASCADE"))
        for model, key in [
            (M.Party, "parties"), (M.Job, "jobs"), (M.Container, "containers"),
            (M.Charge, "charges"), (M.CustomsDeclaration, "customs"), (M.Permit, "permits"),
            (M.RefCarrierTariff, "tariffs"), (M.RefStorageRule, "storage"),
            (M.RefHsCode, "hs"), (M.RefTerminal, "terminals"),
            (M.TrackerEntry, "tracker"), (M.DataIssue, "issues"),
        ]:
            if data[key]:
                db.execute(insert(model), data[key])
        email_rows = [{k: v for k, v in e.items() if k != "refs"} for e in data["emails"]]
        if email_rows:
            db.execute(insert(M.Email), email_rows)
        ids = dict(db.execute(text("SELECT file_name, id FROM emails")).all())
        link_rows = [{"email_id": ids[l["file_name"]], "ref_type": l["ref_type"],
                      "ref_value": l["ref_value"], "job_no": l["job_no"],
                      "conflict": l.get("conflict", False)} for l in data["links"]]
        if link_rows:
            db.execute(insert(M.EmailLink), link_rows)
    return {k: len(v) for k, v in data.items()}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    data = collect()
    from app.infra.kv import cache_bump
    cache_bump('analysis')
    counts = load(data)
    for k, v in counts.items():
        log.info("%-12s %d", k, v)
    by_src = Counter(i["source"] for i in data["issues"])
    for src, n in by_src.most_common():
        log.info("  issues %-28s %d", src, n)


if __name__ == "__main__":
    main()
