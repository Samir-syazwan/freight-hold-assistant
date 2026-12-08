"""Demurrage & detention calculator - all arithmetic in Python (POL-01 s2.4).

Rules (TAR-01 v3, POL-01 v2), with the day-count convention confirmed against
the billed DEM/DET lines in LEGACY_CHARGES:
  import: combined D&D from discharge to empty return;  days used = return - discharge
  export: detention from empty pick-up (gate out) to full gate-in; days used = gate_in - gate_out
  chargeable = max(0, days used - free days)            (POL-01 s2.1)
  tiers in order, per container                          (TAR-01 s3.1)
  days caused by a hold = min(chargeable, hold days)     (POL-01 s2.2)
  amount for a cause = total * days caused / chargeable  (POL-01 s2.3)
Open containers accrue up to `as_of` (scenario today).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal("0.01")


@dataclass
class Tariff:
    carrier_code: str
    import_free_days: int
    export_free_days: int
    tiers: list[tuple[int | None, Decimal, Decimal]]  # (days or None=thereafter, rate20, rate40)


@dataclass
class ContainerDD:
    container_no: str
    size_ft: int
    start: date | None
    end: date | None
    end_is_estimate: bool       # True when still open (accruing to as_of)
    days_used: int
    free_days: int
    chargeable_days: int
    amount: Decimal
    breakdown: list[dict] = field(default_factory=list)  # [{days, rate, amount}]


def tariff_from_rows(rows: list) -> Tariff:
    """rows: RefCarrierTariff ORM objects for one carrier (tier rows)."""
    rows = sorted(rows, key=lambda r: (r.tier_days is None, r.tier_days or 0))
    return Tariff(rows[0].carrier_code, rows[0].import_combined_free_days, rows[0].export_empty_detention_free_days,
                  [(r.tier_days, Decimal(r.rate_20ft), Decimal(r.rate_40ft)) for r in rows])


def tier_amount(chargeable: int, size_ft: int, tariff: Tariff) -> tuple[Decimal, list[dict]]:
    left, total, parts = chargeable, Decimal(0), []
    for days, r20, r40 in tariff.tiers:
        if left <= 0:
            break
        n = left if days is None else min(days, left)
        rate = r20 if size_ft == 20 else r40
        parts.append({"days": n, "rate": rate, "amount": rate * n})
        total += rate * n
        left -= n
    if left > 0:
        raise ValueError("tariff has no 'thereafter' tier")
    return total.quantize(CENT), parts


def container_dd(container_no: str, size_ft: int, direction: str, tariff: Tariff,
                 discharge: date | None, gate_out: date | None, gate_in: date | None,
                 empty_return: date | None, as_of: date) -> ContainerDD:
    if direction == "IMPORT":
        start, end, free = discharge, empty_return, tariff.import_free_days
    else:
        start, end, free = gate_out, gate_in, tariff.export_free_days
    estimate = False
    if start is None:
        return ContainerDD(container_no, size_ft, None, None, False, 0, free, 0, Decimal(0))
    if end is None:
        end, estimate = as_of, True
    used = max(0, (end - start).days)
    chargeable = max(0, used - free)
    amount, parts = tier_amount(chargeable, size_ft, tariff)
    return ContainerDD(container_no, size_ft, start, end, estimate, used, free, chargeable, amount, parts)


def storage_amount(days_in_port: int, size_ft: int, free_days: int, rate20: Decimal, rate40: Decimal) -> tuple[int, Decimal]:
    """Port storage for rolled export boxes (TAR-01 s4.1)."""
    days = max(0, days_in_port - free_days)
    return days, (Decimal(days) * (rate20 if size_ft == 20 else rate40)).quantize(CENT)


def attribute(chargeable: int, total: Decimal, holds: list[dict]) -> dict:
    """Split chargeable days and amount by cause (POL-01 s2.2-2.3).

    holds: [{"cause", "payer", "hold_days"}]. Returns per-cause rows, the
    unattributed remainder, and an overlap flag when causes claim more days
    than are chargeable (POL-01 gives no rule for overlaps -> supervisor).
    """
    rows = []
    for h in holds:
        caused = min(chargeable, max(0, h["hold_days"]))
        amt = (total * caused / chargeable).quantize(CENT, ROUND_HALF_UP) if chargeable else Decimal(0)
        rows.append({**h, "days_caused": caused, "amount": amt})
    claimed = sum(r["days_caused"] for r in rows)
    overlap = claimed > chargeable
    unattributed = max(0, chargeable - claimed)
    un_amt = (total * unattributed / chargeable).quantize(CENT, ROUND_HALF_UP) if chargeable else Decimal(0)
    return {"rows": rows, "overlap": overlap, "unattributed_days": unattributed, "unattributed_amount": un_amt}
