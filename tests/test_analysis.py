"""Phase 5 tests: D&D arithmetic (TAR-01/POL-01), signals, engine, API."""
from datetime import date
from decimal import Decimal

import pytest

from app.analysis.dd import Tariff, attribute, container_dd, storage_amount, tier_amount
from app.analysis.signals import email_signals, remark_signals

PLCN = Tariff("PLCN", 5, 4, [(5, Decimal(90), Decimal(160)), (None, Decimal(150), Decimal(260))])
MRDN = Tariff("MRDN", 7, 5, [(7, Decimal(85), Decimal(150)), (None, Decimal(135), Decimal(240))])


def test_tiers_in_order_per_container():
    assert tier_amount(6, 40, PLCN)[0] == Decimal("1060.00")      # 5x160 + 1x260
    assert tier_amount(9, 40, MRDN)[0] == Decimal("1530.00")      # 7x150 + 2x240
    assert tier_amount(3, 20, PLCN)[0] == Decimal("270.00")
    assert tier_amount(0, 20, PLCN)[0] == Decimal("0.00")


def test_import_day_count_matches_billing_convention():
    # discharge 17/06, empty return 28/06 -> 11 days used, 6 chargeable (billed 6D RM1,060)
    d = container_dd("X", 40, "IMPORT", PLCN, date(2026, 6, 17), date(2026, 6, 24), None, date(2026, 6, 28), date(2026, 11, 20))
    assert (d.days_used, d.chargeable_days, d.amount, d.end_is_estimate) == (11, 6, Decimal("1060.00"), False)


def test_export_detention_and_open_container_accrues():
    d = container_dd("X", 40, "EXPORT", PLCN, None, date(2026, 6, 19), date(2026, 6, 30), None, date(2026, 11, 20))
    assert (d.chargeable_days, d.amount) == (7, Decimal("1320.00"))
    open_ = container_dd("X", 20, "IMPORT", PLCN, date(2026, 11, 10), None, None, None, date(2026, 11, 20))
    assert open_.end_is_estimate and open_.chargeable_days == 5


def test_pol01_attribution():
    # 6 chargeable days, RM1,060; hold of 3 days -> 3 days caused, amount = 1060*3/6
    r = attribute(6, Decimal("1060.00"), [{"cause": "DUTY_UNPAID", "payer": "Consignee", "hold_days": 3}])
    assert r["rows"][0]["days_caused"] == 3 and r["rows"][0]["amount"] == Decimal("530.00")
    assert r["unattributed_days"] == 3 and not r["overlap"]
    # hold longer than chargeable -> capped at chargeable (POL-01 s2.2)
    r = attribute(6, Decimal("1060.00"), [{"cause": "X", "payer": "P", "hold_days": 20}])
    assert r["rows"][0]["days_caused"] == 6 and r["unattributed_days"] == 0
    # two causes claiming more than chargeable -> overlap flagged, not silently split
    r = attribute(4, Decimal("400"), [{"cause": "A", "payer": "P", "hold_days": 3}, {"cause": "B", "payer": "Q", "hold_days": 3}])
    assert r["overlap"]


def test_storage_after_four_free_days():
    assert storage_amount(10, 40, 4, Decimal(30), Decimal(60)) == (6, Decimal("360.00"))
    assert storage_amount(3, 20, 4, Decimal(30), Decimal(60)) == (0, Decimal("0.00"))


@pytest.mark.parametrize("text,cause", [
    ("Customs has queried the HS classification. Tariff classification doubtful", "HS_QUERY"),
    ("declared CIF value is lower than reference price", "VALUATION_QUERY"),
    ("Container selected for physical examination at Westports", "CUSTOMS_EXAM"),
    ("Import duty and SST payable; release only after payment", "DUTY_UNPAID"),
    ("D/O for B/L X on hold. Reason: prepaid ocean freight not settled", "DO_HOLD"),
    ("Boss, no trailer available this week, peak season. Earliest pickup 12/07.", "HAULIER_SHORTAGE"),
    ("due to space constraint your cargo is rolled to the next sailing 11/07/2026", "ROLLED"),
    ("We have not received the VGM (verified gross mass) certificate", "VGM_MISSING"),
])
def test_email_patterns(text, cause):
    sigs = email_signals("subject", text, date(2026, 7, 1), "f.eml", "snippet")
    assert cause in {s.code for s in sigs if s.kind == "cause"}


def test_k2_mismatch_is_not_a_bl_document_mismatch():
    sigs = email_signals("K2 query - EX1", "K2 export declaration queried - description and quantity do not match the invoice",
                         date(2026, 6, 21), "f", "s")
    codes = {s.code for s in sigs}
    assert "K2_QUERY" in codes and "DOC_MISMATCH" not in codes


def test_stated_dates_use_email_year():
    s = [x for x in email_signals("Roll notice", "rolled to the next sailing 11/07", date(2026, 7, 2), "f", "s") if x.code == "ROLLED"][0]
    assert s.stated_date == date(2026, 7, 11)


@pytest.mark.parametrize("remark,cause", [
    ("lesen eksport tunggu", "EXPORT_PERMIT"), ("kontena kosong takde", "EMPTY_SHORTAGE"),
    ("k2 kena query kastam", "K2_QUERY"), ("D/O belum release, frt origin tak bayar", "DO_HOLD"),
    ("tunggu VGM", "VGM_MISSING"), ("OGA approval pending", "PERMIT_PENDING"), ("yard full, delay", "CONGESTION"),
])
def test_bilingual_remarks(remark, cause):
    assert cause in {s.code for s in remark_signals(remark, "r")}


def test_vague_remark_gives_no_cause():
    assert remark_signals("delay - pls chase", "r") == [] and remark_signals("status?", "r") == []


# --- integration (local data only; skipped when not loaded) ---------------------
def _has_data():
    try:
        from app import models as M
        from app.db import SessionLocal
        with SessionLocal() as db:
            return db.get(M.Job, "IM260001") is not None
    except Exception:
        return False


needs_data = pytest.mark.skipif(not _has_data(), reason="local project data not loaded")


@needs_data
def test_engine_on_known_jobs():
    from app.analysis.engine import analyze_job
    from app.db import SessionLocal
    from app.privacy.dictionary import build_masker
    with SessionLocal() as db:
        m = build_masker(db)
        r = analyze_job(db, "IM260001", m)
        assert r["primary_cause"]["code"] == "DOC_MISMATCH"
        assert r["dd"]["total"] == "1060.00" and r["dd"]["chargeable_days"] == 6
        assert r["dd"]["by_cause"][0]["days_caused"] == 6
        assert all(b["status"] == "matches tariff" for b in r["dd"]["billed"])
        r = analyze_job(db, "IM260091", m)
        assert any(f.startswith("BILLING_DISCREPANCY") for f in r["flags"])
        r = analyze_job(db, "IM260099", m)  # tracker says 'on hold' without any cause
        assert r["primary_cause"] is None and any(f.startswith("NOT_ENOUGH_EVIDENCE") for f in r["flags"])


@needs_data
def test_api_resolution_and_validation(staff_headers):
    from fastapi.testclient import TestClient
    from app.main import app
    c, hd = TestClient(app), staff_headers("ops_exec")
    assert c.get("/api/shipments/KMRU 143608 9/analysis", headers=hd).json()["job_no"] == "IM260001"
    assert c.get("/api/shipments/IM999999/analysis", headers=hd).status_code == 404
    assert c.get("/api/shipments/'; drop table x;--/analysis", headers=hd).status_code == 422
