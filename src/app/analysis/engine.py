"""Shipment hold/delay analysis: evidence -> timeline -> holds -> primary cause -> D&D split.

Deterministic (no AI). Output text is masked (vault tokens) so it can be shown
to any staff role and, later, passed to the drafting model.

Assumptions (also in PROGRESS.md):
- A hold starts on the date of its first dated signal (email / notice) and ends
  on the first resolving event after it (see causes.resolves_by); still open -> as_of.
- For D&D, a hold only counts inside the container's D&D period (discharge->return
  for imports, empty pick-up->gate-in for exports); then POL-01 s2.2 applies.
- Tracker remarks have no date: they corroborate a cause but never define a period.
- Emails whose references point to more than one job are not used as evidence
  for either job; they are listed as conflicting.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app import models as M
from app.analysis.causes import CAUSES
from app.analysis.dd import attribute, container_dd, storage_amount, tariff_from_rows
from app.analysis.signals import FREE_TIME_ENDS_RE, Signal, email_signals, remark_signals
from app.config import get_settings
from app.ingest.normalize import norm_bl, norm_container, norm_job
from app.privacy.masker import Masker

SNIPPET_LEN = 240
VAGUE_RE = re.compile(r"hold|delay|tahan|pending|stuck|waiting", re.I)


@dataclass
class Hold:
    cause: str
    start: date | None
    end: date | None
    open: bool
    evidence: list[dict] = field(default_factory=list)
    inferred: bool = False  # period taken from structured dates, not from a dated signal

    @property
    def days(self) -> int:
        return (self.end - self.start).days if self.start and self.end else 0


# --- reference resolution ---------------------------------------------------------
def resolve_jobs(db: Session, ref: str) -> list[str]:
    """Job no., B/L or container number -> job numbers (never guessed)."""
    if j := norm_job(ref):
        return [j] if db.get(M.Job, j) else []
    if b := norm_bl(ref):
        return list(db.scalars(select(M.Job.job_no).where(M.Job.bl_no == b)))
    if c := norm_container(ref):
        return sorted(set(db.scalars(select(M.Container.job_no).where(M.Container.container_no == c))))
    return []


# --- evidence ---------------------------------------------------------------------
def _snip(masker: Masker, text: str) -> str:
    body = re.split(r"\n\s*(Best regards|Regards|Thanks|Terima kasih)", text)[0]
    return re.sub(r"\s+", " ", masker.mask(body).text).strip()[:SNIPPET_LEN]


def collect(db: Session, job: M.Job, masker: Masker) -> dict:
    jn = job.job_no
    ctx = {
        "containers": list(db.scalars(select(M.Container).where(M.Container.job_no == jn))),
        "customs": list(db.scalars(select(M.CustomsDeclaration).where(M.CustomsDeclaration.job_no == jn))),
        "permits": list(db.scalars(select(M.Permit).where(M.Permit.job_no == jn))),
        "tracker": list(db.scalars(select(M.TrackerEntry).where(M.TrackerEntry.job_no == jn))),
        "charges": list(db.scalars(select(M.Charge).where(M.Charge.job_no == jn))),
        "documents": list(db.scalars(select(M.Document).where(M.Document.job_no == jn, M.Document.is_sensitive.is_(False)))),
        "mismatches": list(db.scalars(select(M.DocumentMismatch).where(M.DocumentMismatch.job_no == jn,
                                                                       M.DocumentMismatch.verdict.in_(["mismatch", "ocr_uncertain"])))),
    }
    links = db.execute(select(M.EmailLink.email_id, M.EmailLink.conflict).where(M.EmailLink.job_no == jn)).all()
    ids = {i for i, _ in links}
    conflicted = {i for i, c in links if c}
    emails = list(db.scalars(select(M.Email).where(M.Email.id.in_(ids)).order_by(M.Email.sent_at))) if ids else []
    ctx["emails"] = [e for e in emails if e.id not in conflicted]
    ctx["conflicting_emails"] = [e for e in emails if e.id in conflicted]
    ctx["signals"] = []
    for e in ctx["emails"]:
        snip = _snip(masker, e.subject + ": " + e.body)
        sigs = email_signals(e.subject, e.body, e.sent_at.date(), e.file_name, snip)
        if not any(s.kind == "cause" for s in sigs):
            # Unseen wording: semantic fallback grounded in the SOP 'How to recognise it' sections.
            try:
                from app.analysis.semantic import semantic_cause
                body = re.split(r"\n\s*(Best regards|Regards|Thanks|Terima kasih)", e.body)[0]
                hit = semantic_cause(masker.mask(e.subject + "\n" + body).text, job.direction)
            except Exception:          # embedding service down -> patterns only (degraded)
                hit = None
            if hit:
                sigs.append(Signal("cause", hit[0], e.sent_at.date(), "email", e.file_name,
                                   f"[meaning match {hit[1]}] {snip}"))
        ctx["signals"] += sigs
    for t in ctx["tracker"]:
        for s in remark_signals(t.remarks, f"Ops_Tracker {t.sheet} row {t.row_no}"):
            s.snippet = masker.mask(s.snippet).text
            ctx["signals"].append(s)
    for d in ctx["documents"]:
        if d.doc_type != "NOTICE":
            continue
        # Detect on the raw local text (the masked copy may have lost garbled lines);
        # only the masked text is ever shown or sent onward.
        raw = "\n".join(l["text"] for p in db.scalars(select(M.DocumentPage).where(
            M.DocumentPage.file_sha256 == d.file_sha256, M.DocumentPage.page_no.between(d.page_from, d.page_to)))
            for l in p.page_json["lines"])
        if re.search(r"D/O .*(on )?hold|HOLD\s*NOTICE|not settled|not surrendered", raw, re.I):
            ctx["signals"].append(Signal("cause", "DO_HOLD", _notice_date(raw), "document",
                                         f"{d.file_name} p{d.page_from + 1}", re.sub(r"\s+", " ", d.masked_text)[:SNIPPET_LEN]))
    # Structured: permit approved after the D&D period started (SOP-IMP-04 / SOP-EXP-02).
    starts = [c.discharge_date if job.direction == "IMPORT" else c.gate_out_date for c in ctx["containers"]]
    starts = [s for s in starts if s]
    for p in ctx["permits"]:
        if starts and p.approved_date and p.approved_date > min(starts):
            code = "PERMIT_PENDING" if job.direction == "IMPORT" else "EXPORT_PERMIT"
            on = max(min(starts), p.applied_date) if p.applied_date else min(starts)
            ctx["signals"].append(Signal("cause", code, on, "field", f"SE16_PRMMST {p.permit_no}",
                                         f"{p.permit_type}: applied {p.applied_date}, approved {p.approved_date} "
                                         f"(after {'discharge' if job.direction == 'IMPORT' else 'empty pick-up'} {min(starts)})"))
    return ctx


_MON = {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}


def _notice_date(raw: str) -> date | None:
    from app.ingest.normalize import parse_date
    m = re.search(r"DATE\s*\n?\s*(\d{2}/\d{2}/\d{4})", raw)
    if m:
        try:
            return parse_date(m.group(1))
        except ValueError:
            pass
    m = re.search(r"RECEIVED.{0,4}?(\d{1,2})\s?([A-Z]{3})\s?(\d{4})", raw.upper())  # tolerates OCR noise: "RECEIVED016 AUG"
    if m and m.group(2) in _MON:
        try:
            return date(int(m.group(3)), _MON[m.group(2)], int(m.group(1)))
        except ValueError:
            return None
    return None


# --- timeline ---------------------------------------------------------------------
def timeline(job: M.Job, ctx: dict) -> list[dict]:
    ev: list[dict] = []

    def add(on, what, source, ref, detail=""):
        if on:
            ev.append({"date": on, "event": what, "source": source, "ref": ref, "detail": detail})

    add(job.eta_etd, "ETA" if job.direction == "IMPORT" else "ETD", "field", "LEGACY_JOB_LIST", job.vessel or "")
    for c in ctx["containers"]:
        r = f"LEGACY_CONTAINER_LIST {c.container_no}"
        add(c.discharge_date, "Discharged", "field", r)
        add(c.gate_out_date, "Gate out (full)" if job.direction == "IMPORT" else "Empty picked up", "field", r)
        add(c.gate_in_date, "Gate in (full, export)", "field", r)
        add(c.empty_return_date, "Empty returned", "field", r)
    for k in ctx["customs"]:
        r = f"SE16_CUSREF {k.form_type} {k.form_no}"
        add(k.submit_date, f"{k.form_type} submitted", "field", r)
        add(k.approval_date, f"{k.form_type} approved/released ({k.status})", "field", r)
    for p in ctx["permits"]:
        r = f"SE16_PRMMST {p.permit_no}"
        add(p.applied_date, f"Permit applied: {p.permit_type}", "field", r)
        add(p.approved_date, f"Permit approved: {p.permit_type}", "field", r)
    for t in ctx["tracker"]:
        add(t.cutoff_date, "Cut-off (tracker)", "tracker", f"Ops_Tracker {t.sheet} row {t.row_no}")
    for s in ctx["signals"]:
        if s.on:
            label = CAUSES[s.code].label if s.kind == "cause" else s.code.replace("_", " ")
            add(s.on, label, s.source, s.ref, s.snippet)
    # de-duplicate identical rows (several containers share dates)
    seen, out = set(), []
    for e in sorted(ev, key=lambda e: (e["date"], e["event"])):
        k = (e["date"], e["event"], e["source"])
        if k not in seen:
            seen.add(k)
            out.append({**e, "date": e["date"].isoformat()})
    return out


# --- holds ------------------------------------------------------------------------
def _resolution_dates(job: M.Job, ctx: dict) -> dict[str, list[date]]:
    r: dict[str, list[date]] = defaultdict(list)
    for s in ctx["signals"]:
        if s.kind == "event" and s.code == "released" and s.on:
            r["released"].append(s.on)
    for k in ctx["customs"]:
        if k.approval_date:
            r["customs_approved"].append(k.approval_date)
    for p in ctx["permits"]:
        if p.approved_date:
            r["permit_approved"].append(p.approved_date)
    for c in ctx["containers"]:
        for name, d in (("discharged", c.discharge_date), ("gate_out", c.gate_out_date), ("gate_in", c.gate_in_date)):
            if d:
                r[name].append(d)
    return r


def build_holds(job: M.Job, ctx: dict, as_of: date) -> list[Hold]:
    res = _resolution_dates(job, ctx)
    by_cause: dict[str, list[Signal]] = defaultdict(list)
    for s in ctx["signals"]:
        if s.kind == "cause" and CAUSES[s.code].direction == job.direction:
            by_cause[s.code].append(s)
    holds = []
    for code, sigs in by_cause.items():
        dated = sorted([s for s in sigs if s.on], key=lambda s: s.on)
        start = dated[0].on if dated else None
        end, open_ = None, False
        if start:
            for how in CAUSES[code].resolves_by:
                if how == "stated_date":
                    cands = [s.stated_date for s in dated if s.stated_date and s.stated_date >= start]
                else:
                    cands = [d for d in res.get(how, []) if d >= start]
                if cands:
                    end = min(cands)
                    break
            if end is None or end > as_of:     # a future date (e.g. 'next vessel 28/11') is not a resolution yet
                end, open_ = as_of, True
        evidence = [{"source": s.source, "ref": s.ref, "date": s.on.isoformat() if s.on else None,
                     "snippet": s.snippet} for s in sigs]
        holds.append(Hold(code, start, end, open_, evidence))
    return holds


def _structured_evidence(job: M.Job, ctx: dict, holds: list[Hold]) -> None:
    """Attach SE16 fields and document mismatches to matching holds as extra evidence."""
    by = {h.cause: h for h in holds}
    for k in ctx["customs"]:
        f = {"source": "field", "ref": f"SE16_CUSREF {k.form_no}", "date": k.approval_date.isoformat() if k.approval_date else None,
             "snippet": f"{k.form_type} status={k.status} submitted={k.submit_date} approved={k.approval_date}"}
        for code in ("HS_QUERY", "VALUATION_QUERY", "CUSTOMS_EXAM", "K2_QUERY", "DUTY_UNPAID"):
            if code in by:
                by[code].evidence.append(f)
    for p in ctx["permits"]:
        f = {"source": "field", "ref": f"SE16_PRMMST {p.permit_no}", "date": p.approved_date.isoformat() if p.approved_date else None,
             "snippet": f"{p.permit_type}: status={p.status} applied={p.applied_date} approved={p.approved_date}"}
        for code in ("PERMIT_PENDING", "EXPORT_PERMIT"):
            if code in by:
                by[code].evidence.append(f)
    for h in holds:  # de-duplicate evidence (same ref may come from a signal and from the field pass)
        seen, uniq = set(), []
        for e in h.evidence:
            if (e["source"], e["ref"]) not in seen:
                seen.add((e["source"], e["ref"])); uniq.append(e)
        h.evidence = uniq
    if "DOC_MISMATCH" in by or (job.direction == "IMPORT" and any(m.verdict == "mismatch" for m in ctx["mismatches"])):
        h = by.get("DOC_MISMATCH")
        for m in ctx["mismatches"]:
            item = {"source": "document", "ref": f"document_mismatches #{m.id} ({m.check}, {m.verdict})", "date": None,
                    "snippet": f"{m.field_a}={m.value_a_masked} vs {m.field_b}={m.value_b_masked}"}
            if h:
                h.evidence.append(item)



PRE_RELEASE = {"HS_QUERY", "VALUATION_QUERY", "CUSTOMS_EXAM", "PERMIT_PENDING", "DUTY_UNPAID", "DO_HOLD", "DOC_MISMATCH"}
POST_RELEASE = {"CONGESTION", "CONSIGNEE_NOT_READY", "HAULIER_SHORTAGE"}
PRE_GATE_IN = {"K2_QUERY", "EXPORT_PERMIT", "VGM_MISSING", "LATE_DOCS"}


def _infer_undated(job: M.Job, ctx: dict, holds: list[Hold]) -> None:
    """Give an undated (remark-only) hold the structural window of its phase, but only
    when it is the only cause in that phase - otherwise it stays undated."""
    res = _resolution_dates(job, ctx)
    first = lambda k: min(res[k]) if res.get(k) else None
    released, gate_out, gate_in = first("released"), first("gate_out"), first("gate_in")
    discharged = first("discharged")
    phases = ([(PRE_RELEASE, discharged, released), (POST_RELEASE, released, gate_out)] if job.direction == "IMPORT"
              else [(PRE_GATE_IN, gate_out, gate_in)])
    for codes, a, b in phases:
        in_phase = [h for h in holds if h.cause in codes]
        undated = [h for h in in_phase if h.start is None]
        if len(undated) == 1 and len(in_phase) == 1 and a and b and b > a:
            h = undated[0]
            h.start, h.end, h.inferred = a, b, True


# --- main -------------------------------------------------------------------------
def analyze_job(db: Session, job_no: str, masker: Masker, as_of: date | None = None) -> dict:
    """Cached per job (deterministic for the same data); invalidated by `cache_bump('analysis')`
    after re-ingestion or document processing."""
    from app.infra.kv import cache_get, cache_set, cache_version
    as_of = as_of or get_settings().scenario_today
    ck = f"analysis:{cache_version('analysis')}:{job_no}:{as_of.isoformat()}"
    if (hit := cache_get(ck)) is not None:
        return hit
    res = _analyze_job(db, job_no, masker, as_of)
    if res.get("found"):
        cache_set(ck, res)
    return res


def _analyze_job(db: Session, job_no: str, masker: Masker, as_of: date) -> dict:
    job = db.get(M.Job, job_no)
    if job is None:
        return {"job_no": job_no, "found": False}
    ctx = collect(db, job, masker)
    holds = build_holds(job, ctx, as_of)
    _infer_undated(job, ctx, holds)
    _structured_evidence(job, ctx, holds)

    # D&D per container
    trows = list(db.scalars(select(M.RefCarrierTariff).where(M.RefCarrierTariff.carrier_code == job.carrier_code)))
    dd_rows, dd_total, chargeable = [], Decimal(0), 0
    period_start = period_end = None
    if trows:
        tariff = tariff_from_rows(trows)
        for c in ctx["containers"]:
            d = container_dd(c.container_no, c.size_ft or 20, job.direction, tariff, c.discharge_date,
                             c.gate_out_date, c.gate_in_date, c.empty_return_date, as_of)
            dd_rows.append(d)
            dd_total += d.amount
            chargeable = max(chargeable, d.chargeable_days)
            if d.start:
                period_start = min(period_start or d.start, d.start)
                period_end = max(period_end or d.end, d.end)

    # Clip holds to the D&D period, then POL-01 attribution on the job total.
    att_input = []
    for h in holds:
        cause = CAUSES[h.cause]
        if "dd" not in cause.dd_effect or not h.start or not period_start:
            continue
        s, e = max(h.start, period_start), min(h.end, period_end)
        att_input.append({"cause": h.cause, "label": cause.label, "payer": cause.payer,
                          "procedure": cause.procedure, "hold_days": max(0, (e - s).days),
                          "hold_period": f"{s.isoformat()} to {e.isoformat()}"})
    split = attribute(chargeable, dd_total, att_input) if chargeable else None

    # Billed vs calculated
    billed = [c for c in ctx["charges"] if c.code in ("DEM", "DET")]
    credits = [c for c in ctx["charges"] if c.code == "CRD"]
    billed_check = []
    for c in billed:
        m = re.search(r"(\d+)D", c.description or "")
        days = int(m.group(1)) if m else None
        match = [d for d in dd_rows if d.amount == c.amount_myr]
        billed_check.append({"invoice": c.invoice_no, "description": c.description, "amount": str(c.amount_myr),
                             "days_billed": days,
                             "status": "matches tariff" if match and match[0].chargeable_days == days else
                                       ("amount matches but day count in description differs" if match else "does not match tariff")})

    # Storage for rolled/late export boxes (TAR-01 s4.1), when the new sailing date is known.
    storage = []
    rule = db.get(M.RefStorageRule, "rolled_export_port_storage")
    if job.direction == "EXPORT" and rule:
        # Loading date = a stated next sailing (roll / late-docs hold, or a 'did not make cut-off' notice).
        ends: list[tuple[date, str | None]] = [(h.end, h.cause) for h in holds
                                               if "storage" in CAUSES[h.cause].dd_effect and h.end and not h.open]
        blockers = [h for h in holds if h.cause in PRE_GATE_IN and h.start]
        for s in ctx["signals"]:
            if s.kind == "event" and s.code == "missed_cutoff" and s.stated_date and not ends:
                before = [h for h in blockers if h.start <= s.on]
                ends.append((s.stated_date, max(before, key=lambda h: h.start).cause if before else None))
        for end, cause in ends[:1]:
            for c in ctx["containers"]:
                if c.gate_in_date and end > c.gate_in_date:
                    days, amt = storage_amount((end - c.gate_in_date).days, c.size_ft or 20, rule.free_days,
                                               rule.rate_20ft, rule.rate_40ft)
                    storage.append({"container": c.container_no, "cause": cause, "in_port": f"{c.gate_in_date} to {end}",
                                    "chargeable_days": days, "amount": str(amt),
                                    "payer": CAUSES[cause].payer if cause else "Not determined - no recorded cause",
                                    "rule": "TAR-01 s4.1"})

    for c in ctx["charges"]:
        if c.code == "STO":
            m = re.search(r"(\d+)D", c.description or "")
            calc = [x for x in storage if Decimal(x["amount"]) == c.amount_myr]
            billed_check.append({"invoice": c.invoice_no, "description": c.description, "amount": str(c.amount_myr),
                                 "days_billed": int(m.group(1)) if m else None,
                                 "status": "matches tariff" if calc else "storage period not verifiable from evidence"})

    # Primary cause
    active = [h for h in holds if h.open]
    flags = []
    if split and split["rows"]:
        primary = max(split["rows"], key=lambda r: (r["days_caused"], r["hold_days"]))["cause"]
    elif active:
        primary = max(active, key=lambda h: h.start).cause
    elif holds:
        primary = max(holds, key=lambda h: (h.days, len(h.evidence))).cause
    else:
        primary = None
    vague = [t for t in ctx["tracker"] if t.remarks and VAGUE_RE.search(t.remarks)
             and not remark_signals(t.remarks, "")]
    if primary is None:
        if job.status in ("HLD", "QRY") or chargeable or vague:
            flags.append("NOT_ENOUGH_EVIDENCE: no recorded cause for the hold/charges - manual review")
        else:
            flags.append("NO_HOLD_FOUND")
    if split and split["overlap"]:
        flags.append("OVERLAPPING_CAUSES: causes claim more days than chargeable; POL-01 has no overlap rule - supervisor to decide")
    if split and split["unattributed_days"]:
        flags.append(f"UNATTRIBUTED_DAYS: {split['unattributed_days']} chargeable day(s) not covered by any recorded hold")
    if any(h.inferred for h in holds):
        flags.append("INFERRED_PERIOD: a hold period was inferred from release/gate dates (remark had no date)")
    undated = [h.cause for h in holds if h.start is None]
    if undated:
        flags.append(f"UNDATED_SIGNALS: {', '.join(undated)} only in tracker remarks (no date)")
    if ctx["conflicting_emails"]:
        flags.append(f"CONFLICTING_REFERENCES: {len(ctx['conflicting_emails'])} email(s) reference another job too - not used")
    if any(b["status"] in ("does not match tariff", "amount matches but day count in description differs")
           for b in billed_check):
        flags.append("BILLING_DISCREPANCY: a billed D&D line does not match the tariff calculation")
    if any(b["status"].startswith("storage period not verifiable") for b in billed_check):
        flags.append("STORAGE_UNVERIFIED: billed port storage, but the loading date is not in the evidence")
    dated_holds = [h for h in holds if h.start]
    if len({h.cause for h in dated_holds}) > 1 and not split:
        flags.append("MULTIPLE_CAUSES: more than one cause recorded")

    def evidence_strength(h: Hold) -> str:
        kinds = {e["source"] for e in h.evidence}
        return "strong" if len(kinds) >= 2 else ("moderate" if kinds & {"email", "document", "field"} else "weak")

    return {
        "job_no": job.job_no, "found": True, "direction": job.direction, "status": job.status,
        "bl_no": job.bl_no, "carrier": job.carrier_code, "vessel": job.vessel,
        "eta_etd": job.eta_etd.isoformat() if job.eta_etd else None, "as_of": as_of.isoformat(),
        "primary_cause": ({"code": primary, "label": CAUSES[primary].label, "payer": CAUSES[primary].payer,
                           "procedure": CAUSES[primary].procedure} if primary else None),
        "holds": [{"cause": h.cause, "label": CAUSES[h.cause].label, "start": h.start.isoformat() if h.start else None,
                   "end": h.end.isoformat() if h.end else None, "open": h.open, "days": h.days,
                   "payer": CAUSES[h.cause].payer, "procedure": CAUSES[h.cause].procedure,
                   "strength": "inferred" if h.inferred else evidence_strength(h), "inferred": h.inferred,
                   "evidence": h.evidence} for h in holds],
        "timeline": timeline(job, ctx),
        "dd": {
            "free_days": dd_rows[0].free_days if dd_rows else None,
            "chargeable_days": chargeable, "total": str(dd_total.quantize(Decimal("0.01"))),
            "accruing": any(d.end_is_estimate for d in dd_rows),
            "containers": [{**{k: v for k, v in asdict(d).items() if k != "breakdown"},
                            "start": d.start.isoformat() if d.start else None, "end": d.end.isoformat() if d.end else None,
                            "free_time_ends": (d.start + timedelta(days=d.free_days)).isoformat() if d.start else None,
                            "amount": str(d.amount),
                            "breakdown": [{"days": b["days"], "rate": str(b["rate"]), "amount": str(b["amount"])} for b in d.breakdown]}
                           for d in dd_rows],
            "by_cause": ([{**{k: v for k, v in r.items()}, "amount": str(r["amount"])} for r in split["rows"]] if split else []),
            "unattributed": ({"days": split["unattributed_days"], "amount": str(split["unattributed_amount"])} if split else None),
            "billed": billed_check,
            "credit_notes": [{"invoice": c.invoice_no, "description": c.description, "amount": str(c.amount_myr)} for c in credits],
            "storage": storage,
            "rules": "TAR-01 v3 s1.2-1.3, s3.1; POL-01 v2 s2.1-2.3",
        },
        "conflicting_evidence": [{"source": "email", "ref": e.file_name, "snippet": _snip(masker, e.subject)}
                                 for e in ctx["conflicting_emails"]],
        "flags": flags,
    }
