"""Cause catalogue. Every cause, payer and D&D rule is taken from the current
company procedures (PROCEDURE_REGISTER status=Current); the citation is kept
with the cause so answers can show where the rule comes from.

`resolves_by` names the timeline events that end the hold (first one after the
hold started wins), see engine.py.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Cause:
    code: str
    label: str
    direction: str            # IMPORT | EXPORT
    payer: str                # who pays D&D, as written in the procedure
    procedure: str            # doc code + section
    dd_effect: tuple[str, ...]  # "dd" (container D&D) and/or "storage" (port storage); () = none
    resolves_by: tuple[str, ...]


CAUSES: dict[str, Cause] = {c.code: c for c in [
    # --- imports ---------------------------------------------------------------
    Cause("HS_QUERY", "Customs query on HS classification", "IMPORT", "Consignee",
          "SOP-IMP-01 s5.1", ("dd",), ("customs_approved", "released")),
    Cause("VALUATION_QUERY", "Customs query on declared value", "IMPORT", "Consignee",
          "SOP-IMP-02 s5.1", ("dd",), ("customs_approved", "released")),
    Cause("CUSTOMS_EXAM", "Customs physical examination", "IMPORT",
          "Consignee (waiver may be requested from the carrier with the examination report)",
          "SOP-IMP-03 s5.2; POL-01 s3", ("dd",), ("customs_approved", "released")),
    Cause("PERMIT_PENDING", "Import permit / agency approval pending", "IMPORT", "Consignee",
          "SOP-IMP-04 s5.1", ("dd",), ("permit_approved", "released")),
    Cause("DUTY_UNPAID", "Duty and tax payment pending", "IMPORT", "Consignee",
          "SOP-IMP-05 s5.1", ("dd",), ("released",)),
    Cause("DO_HOLD", "Delivery order held by shipping line (freight unpaid / original B/L)", "IMPORT",
          "Billed to consignee; recoverable from the shipper/supplier",
          "SOP-IMP-06 s5.1; POL-01 s3", ("dd",), ("released",)),
    Cause("DOC_MISMATCH", "Document mismatch / amendment", "IMPORT",
          "Party who made the error, usually the shipper; the line bills the consignee",
          "SOP-IMP-07 s5.1; POL-01 s3", ("dd",), ("released",)),
    Cause("VESSEL_DELAY", "Vessel delay", "IMPORT", "No D&D (free time starts at discharge)",
          "SOP-IMP-08 s3.3, s6.1", (), ("discharged",)),
    Cause("CONGESTION", "Port / yard congestion", "IMPORT", "Claim from carrier or terminal",
          "SOP-IMP-08 s6.2; POL-01 s3", ("dd",), ("gate_out",)),
    Cause("CONSIGNEE_NOT_READY", "Consignee not ready to receive", "IMPORT", "Consignee",
          "SOP-IMP-09 s6.1", ("dd",), ("gate_out",)),
    Cause("HAULIER_SHORTAGE", "Haulier / trailer shortage", "IMPORT",
          "Absorbed by the company only when the company booked the haulier, subject to supervisor approval",
          "SOP-IMP-09 s6.2; POL-01 s3", ("dd",), ("stated_date", "gate_out")),
    # --- exports ---------------------------------------------------------------
    Cause("LATE_DOCS", "Missed cut-off: late documents", "EXPORT", "Exporter",
          "SOP-EXP-01 s6.1", ("dd", "storage"), ("stated_date", "gate_in")),
    Cause("VGM_MISSING", "Missed cut-off: VGM not filed", "EXPORT", "Exporter",
          "SOP-EXP-01 s6.1", ("dd", "storage"), ("gate_in",)),
    Cause("K2_QUERY", "Customs query on K2 export declaration", "EXPORT", "Exporter",
          "SOP-EXP-02 s6.1", ("dd",), ("customs_approved", "gate_in")),
    Cause("EXPORT_PERMIT", "Export licence / certificate pending", "EXPORT", "Exporter",
          "SOP-EXP-02 s6.1", ("dd",), ("permit_approved", "customs_approved", "gate_in")),
    Cause("ROLLED", "Cargo rolled by the carrier", "EXPORT", "Claim from carrier (not the exporter)",
          "SOP-EXP-03 s6.1; POL-01 s3", ("storage",), ("stated_date",)),
    Cause("EMPTY_SHORTAGE", "Empty container shortage", "EXPORT", "Claim from carrier (not the exporter)",
          "SOP-EXP-03 s6.1; POL-01 s3", (), ("stated_date", "gate_out")),
]}
