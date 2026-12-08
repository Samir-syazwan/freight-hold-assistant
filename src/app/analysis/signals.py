"""Cause signals from emails, tracker remarks (EN/BM) and documents.

Pure pattern matching - no AI. Each pattern was written from the observed
templates in the exports; unknown wording produces no signal (and the job then
falls back to "not enough evidence").
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from app.ingest.normalize import parse_date

# (cause, pattern) for email subject+body. Order matters only for readability.
EMAIL_PATTERNS: list[tuple[str, re.Pattern]] = [(c, re.compile(p, re.I)) for c, p in [
    ("HS_QUERY", r"tariff classification|HS classification|customs query HS"),
    ("VALUATION_QUERY", r"valuation (unit|query)|declared CIF value is lower|customs query value"),
    ("CUSTOMS_EXAM", r"physical examination|customs examination"),
    ("PERMIT_PENDING", r"import permit .*(not been approved|pending)|permit not approved|agency requested additional"),
    ("DUTY_UNPAID", r"duty and SST payable|duty payment required|not received funds"),
    ("DO_HOLD", r"D/O .*(on hold|cannot be released)|freight .*(unpaid|not settled)|original B/L not surrendered"),
    ("DOC_MISMATCH", r"B/L details do not match|discrepancy B/L|amend(ed)? (the )?B/L|amendment"),
    ("VESSEL_DELAY", r"vessel delay|revised ETA|new ETA|delayed arrival"),
    ("CONGESTION", r"yard (utilisation|congestion)|port congestion|berthing .* delays"),
    ("CONSIGNEE_NOT_READY", r"warehouse (is )?full|not ready to receive|postpone delivery|delay delivery"),
    ("HAULIER_SHORTAGE", r"no trailer|trailer (not )?available|haulier shortage|no driver"),
    ("LATE_DOCS", r"documents received after the cut-?off|still do not have the final invoice|late doc"),
    ("VGM_MISSING", r"\bVGM\b"),
    ("K2_QUERY", r"K2 export declaration queried|K2 query"),
    ("EXPORT_PERMIT", r"(export licence|health certificate|export permit|timber export licence).*(pending|not)"),
    ("ROLLED", r"rolled to the next|roll notice|space constraint"),
    ("EMPTY_SHORTAGE", r"no empty|empty release|empty shortage"),
]]

# Tracker remarks are short and mixed English/Malay.
REMARK_PATTERNS: list[tuple[str, re.Pattern]] = [(c, re.compile(p, re.I)) for c, p in [
    ("HS_QUERY", r"\bhs query|k1 query \(hs\)"),
    ("VALUATION_QUERY", r"valuation|value low"),
    ("CUSTOMS_EXAM", r"\bCE selected|kena exam|examination"),
    ("PERMIT_PENDING", r"waiting permit|permit not ready|permit pnd|\bOGA\b|agency approval|approval pending"),
    ("DUTY_UNPAID", r"payment duty|duty\+?sst|duty unpaid"),
    ("DO_HOLD", r"do hold|d/o belum release|frt .*tak bayar|freight unpaid"),
    ("DOC_MISMATCH", r"bl vs inv|mismatch.*amend|shipper amend"),
    ("CONGESTION", r"yard full|congest"),
    ("HAULIER_SHORTAGE", r"no trailer|takde trailer|haulier"),
    ("LATE_DOCS", r"late docs?"),
    ("VGM_MISSING", r"\bvgm\b"),
    ("K2_QUERY", r"\bk2 (kena query|pending|query)"),
    ("EXPORT_PERMIT", r"export permit|lesen eksport"),
    ("ROLLED", r"\brolled"),
    ("EMPTY_SHORTAGE", r"kontena kosong|no empty|empty shortage"),
]]

# Timeline events (not causes) found in emails.
EVENT_PATTERNS: list[tuple[str, re.Pattern]] = [(e, re.compile(p, re.I)) for e, p in [
    ("released", r"customs release obtained and D/O issued"),
    ("arrival_notice", r"ETA Port Klang .*Free time \(combined D&D\)"),
    ("missed_cutoff", r"did not make cut-?off"),
    ("dd_invoice", r"D&D invoice for B/L"),
    ("customer_query", r"where is my container|update status kontena|D&D charges .* please explain|status\?"),
]]

# Dates stated inside the message: "next sailing 02/07/2026", "Earliest pickup 12/07", "until 09/10".
STATED_DATE_RE = re.compile(
    r"(?:next (?:available )?(?:sailing|vessel)|earliest pickup|until|scheduled|rolled to the next sailing)\s*(\d{1,2}/\d{1,2}(?:/\d{4})?)",
    re.I)
FREE_TIME_ENDS_RE = re.compile(r"free time ends\s*(\d{1,2}/\d{1,2}/\d{4})", re.I)


@dataclass
class Signal:
    kind: str           # "cause" | "event"
    code: str           # cause code or event name
    on: date | None     # date the signal was raised
    source: str         # email | tracker | document | field
    ref: str            # file name / sheet:row / table
    snippet: str        # masked text excerpt (safe to show and to send to a model)
    stated_date: date | None = None


def _stated(text: str, year: int) -> date | None:
    m = STATED_DATE_RE.search(text)
    if not m:
        return None
    try:
        return parse_date(m.group(1), default_year=year)
    except ValueError:
        return None


def email_signals(subject: str, body: str, sent: date, ref: str, masked_snippet: str) -> list[Signal]:
    text = f"{subject}\n{body}"
    out = []
    # K2 queries mention "do not match the invoice": not a B/L document mismatch.
    k2 = bool(re.search(r"\bK2\b", text))
    for code, rx in EMAIL_PATTERNS:
        if rx.search(text):
            if code == "DOC_MISMATCH" and k2:
                continue
            out.append(Signal("cause", code, sent, "email", ref, masked_snippet, _stated(text, sent.year)))
    for ev, rx in EVENT_PATTERNS:
        if rx.search(text):
            out.append(Signal("event", ev, sent, "email", ref, masked_snippet, _stated(text, sent.year)))
    return out


def remark_signals(remark: str | None, ref: str) -> list[Signal]:
    if not remark:
        return []
    return [Signal("cause", c, None, "tracker", ref, remark) for c, rx in REMARK_PATTERNS if rx.search(remark)]
