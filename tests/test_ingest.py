"""Unit tests for normalisers, parsers and linking. Uses synthetic data only."""
from datetime import date
from decimal import Decimal

import pytest

from app.ingest import legacy as L
from app.ingest.link import check_tracker, link_emails, match_parties
from app.ingest.normalize import (
    container_check_ok, find_refs, norm_bl, norm_container, norm_job, parse_amount, parse_date,
    split_containers,
)


@pytest.mark.parametrize("raw", ["HRDU 519352 2", "HRDU-5193522", "hrdu5193522", " HRDU5193522 "])
def test_norm_container_formats(raw):
    assert norm_container(raw) == "HRDU5193522"


def test_container_check_digit():
    assert container_check_ok("CSQU3054383")  # ISO 6346 reference example
    assert not container_check_ok("CSQU3054384")


def test_split_containers_dedupes():
    assert split_containers("XQZU4858728, xqzu 485872 8, TZWU-7286172") == ["XQZU4858728", "TZWU7286172"]


def test_ids():
    assert norm_job("im260092") == "IM260092"
    assert norm_bl(" plcn26188348 ") == "PLCN26188348"
    refs = find_refs("Re IM260001 B/L PLCN26188348 cntr KMRU 143608 9")
    assert refs == {"job": ["IM260001"], "bl": ["PLCN26188348"], "container": ["KMRU1436089"]}


@pytest.mark.parametrize("raw,val", [
    ("1.320,00", Decimal("1320.00")), ("830,00-", Decimal("-830.00")),
    ("4,1625", Decimal("4.1625")), ("", None),
])
def test_parse_amount(raw, val):
    assert parse_amount(raw) == val


@pytest.mark.parametrize("raw,val", [
    ("25.06.2026", date(2026, 6, 25)), ("19.06.26", date(2026, 6, 19)),
    ("16/06/2026", date(2026, 6, 16)), ("2026-06-14", date(2026, 6, 14)),
    ("16-Aug", date(2026, 8, 16)), ("23/06", date(2026, 6, 23)), (None, None),
])
def test_parse_date(raw, val):
    assert parse_date(raw, default_year=2026) == val


def test_parse_date_rejects_garbage():
    with pytest.raises(ValueError):
        parse_date("next week")


def test_parse_job_list_paged(tmp_path):
    p = tmp_path / "jobs.txt"
    p.write_text(
        "ACME   JOB LISTING   PAGE 001\n\n"
        "JOB NO     T CUSTOMER NAME           B/L NO               VESSEL            ETA/ETD    STAT\n"
        "-----\n"
        "IM260001   I Alpha Trading Sdn Bhd PLCN26000001         PELICAN BAY       16.06.2026 CLS\n"
        "                        *** SUBTOTAL ***     1 JOBS\n"
        "EX260002   E Beta Exports Sdn Bhd  ORCH26000002         ORCHID SUN        20.11.2026 HLD\n"
        "                           *** TOTAL ***     2 JOBS\n",
        encoding="cp1252",
    )
    rows, issues = L.parse_job_list(p)
    assert issues == []
    assert [r["job_no"] for r in rows] == ["IM260001", "EX260002"]
    assert rows[1]["direction"] == "EXPORT" and rows[1]["status"] == "HLD"
    assert rows[0]["vessel"] == "PELICAN BAY" and rows[0]["eta_etd"] == date(2026, 6, 16)


def test_parse_charges_totals_and_credit(tmp_path):
    p = tmp_path / "c.csv"
    p.write_text(
        "JOB;LN;CODE;DESCRIPTION;CUR;AMOUNT;RATE;INVOICE;POSTED\n"
        "IM260001;1;DEM;DEMURRAGE;MYR;1.000,00;1;INV1;01.07.2026\n"
        "IM260001;2;CRD;CREDIT NOTE;MYR;200,00-;1;INV2;02.07.2026\n"
        "IM260001;3;OFR;OCEAN FREIGHT;USD;100,00;4,2000;INV3;02.07.2026\n"
        "TOTAL IM260001;;;;;1.220,00;;;\n",
        encoding="cp1252",
    )
    rows, issues = L.parse_charges(p)
    assert issues == []
    assert [r["amount_myr"] for r in rows] == [Decimal("1000.00"), Decimal("-200.00"), Decimal("420.00")]


def test_party_match_prefers_full_name_and_reports_ambiguity():
    parties = [{"party_id": "P1", "name": "Alpha Trading Sdn Bhd"},
               {"party_id": "P2", "name": "Alpha Trading Supplies"}]
    jobs = [{"job_no": "IM1", "customer_name_raw": "Alpha Trading S"},
            {"job_no": "IM2", "customer_name_raw": "Alpha Trading S"}]
    tracker = [{"job_no": "IM1", "customer_name": "ALPHA TRADING SDN BHD"}]
    issues = match_parties(jobs, parties, tracker)
    assert jobs[0]["party_id"] == "P1"
    assert jobs[1]["party_id"] is None and len(issues) == 1


def _jobs_cntrs():
    jobs = [{"job_no": "EX260007", "bl_no": "PLCN26000007", "eta_etd": date(2026, 6, 25)}]
    cntrs = [{"job_no": "EX260007", "container_no": "BLNU3083875"}]
    return jobs, cntrs


def test_email_wrong_job_not_guessed_but_hinted():
    jobs, cntrs = _jobs_cntrs()
    emails = [{"file_name": "a.eml", "refs": {"job": ["EX260017"], "bl": [], "container": ["BLNU3083875"]}}]
    links, issues = link_emails(emails, jobs, cntrs)
    assert {(l["ref_value"], l["job_no"]) for l in links} == {("EX260017", None), ("BLNU3083875", "EX260007")}
    assert "other refs point to ['EX260007']" in issues[0]["issue"]
    assert all(l["conflict"] for l in links)


def test_email_refs_to_two_jobs_flagged_conflict():
    jobs, cntrs = _jobs_cntrs()
    jobs.append({"job_no": "EX260017", "bl_no": None, "eta_etd": None})
    emails = [{"file_name": "b.eml", "refs": {"job": ["EX260017"], "bl": [], "container": ["BLNU3083875"]}},
              {"file_name": "c.eml", "refs": {"job": ["EX260007"], "bl": [], "container": ["BLNU3083875"]}}]
    links, issues = link_emails(emails, jobs, cntrs)
    assert {l["file_name"]: l["conflict"] for l in links} == {"b.eml": True, "c.eml": False}
    assert len(issues) == 1


def test_tracker_conflicts_reported():
    jobs, cntrs = _jobs_cntrs()
    tracker = [{"sheet": "S", "job_no": "EX260007", "bl_no": "PLCN26999999",
                "containers": ["BLNU3083875", "TZWU7286172"], "eta_etd": date(2026, 6, 26)}]
    issues = [i["issue"] for i in check_tracker(tracker, jobs, cntrs)]
    assert len(issues) == 3
