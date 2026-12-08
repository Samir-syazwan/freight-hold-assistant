"""Semantic cause detector - fallback when no cause pattern matches (unseen wording, Malay).

Each cause has prototypes taken from its SOP 'How to recognise it' section (current version)
plus a plain description; 'negative' prototypes cover messages that are NOT causes (status
questions, shipment advice, ETA notices, releases, invoices, small talk). A message is given a
cause only if its best cause prototype beats every negative prototype by MARGIN and reaches
THRESHOLD (both calibrated on the real email corpus with `python -m app.analysis.semantic`;
the paraphrase test set is kept out of calibration). Embeddings: local bge-m3 (masked text).
"""
from __future__ import annotations

import json
import math
from functools import lru_cache

PROTOTYPES: dict[str, list[str]] = {
    "HS_QUERY": ["Customs or the declarant asks about the tariff code, product use or composition.",
                 "Customs questions the HS classification and asks for the product catalogue."],
    "VALUATION_QUERY": ["Customs says the declared value looks too low or asks for proof of payment.",
                        "Customs valuation query: price below reference, provide purchase order and payment slip."],
    "CUSTOMS_EXAM": ["Customs selects the declaration for physical examination or scanning with unstuffing.",
                     "The container is selected for customs inspection."],
    "PERMIT_PENDING": ["The goods are controlled and no approved import permit is on file.",
                       "An agency asks for more information before approving the import permit."],
    "DUTY_UNPAID": ["The declaration is approved subject to payment, or the customer has not funded the duty.",
                    "Import duty and sales tax are still unpaid, release only after payment."],
    "DO_HOLD": ["The shipping line holds the delivery order because freight or local charges are unpaid.",
                "The original bill of lading is not surrendered, delivery order not released."],
    "DOC_MISMATCH": ["Consignee name, weight, quantity or description differs between B/L, invoice, packing list or declaration.",
                     "The bill of lading must be amended because it does not match the invoice."],
    "VESSEL_DELAY": ["A vessel delay notice or a new estimated arrival from the carrier.",
                     "The ship arrives later than planned."],
    "CONGESTION": ["Terminal or haulier messages about yard congestion, berthing queues or no gate slots.",
                   "The port yard is congested and gate appointments are delayed."],
    "CONSIGNEE_NOT_READY": ["The box is released but the consignee asks to delay delivery.",
                            "The customer's warehouse cannot receive the goods yet."],
    "HAULIER_SHORTAGE": ["The box is released but no trailer or driver is available.",
                         "The haulier has no truck available to collect the container."],
    "LATE_DOCS": ["Documents arrive after the carrier cut-off.",
                  "The exporter sent the invoice and packing list too late for the vessel."],
    "VGM_MISSING": ["The carrier rejects loading because no verified gross mass (VGM) was filed.",
                    "The weighbridge slip is missing so the terminal will not accept the container."],
    "K2_QUERY": ["Customs queries the export declaration (K2).",
                 "The export declaration was queried by customs and must be resubmitted."],
    "EXPORT_PERMIT": ["The goods need an export licence or certificate that is not yet issued.",
                      "The export licence is still pending approval."],
    "ROLLED": ["The carrier moves the booking to a later vessel.",
               "Cargo was rolled to the next sailing because of lack of space."],
    "EMPTY_SHORTAGE": ["The depot cannot release empty containers.",
                       "No empty container is available at the depot."],
}
NEGATIVES = [
    "The customer asks for a status update and why it is taking so long.",
    "Any update on my container? Please advise.",
    "We have opened the job for your shipment; please send the commercial invoice and packing list.",
    "Vessel ETA notice: free time starts from discharge, please arrange haulier early.",
    "Customs release obtained and delivery order issued; haulier can collect.",
    "Please find the demurrage and detention invoice; payment within 7 days.",
    "Quotation request for a full container to Rotterdam.",
    "Office closed on public holidays.",
    "Lunch on Friday?", "Thank you, noted.", "Please check this one.", "What time is the gate out?",
    "Please confirm the delivery address.", "Happy holidays to the team.",
]
THRESHOLD = 0.69     # calibrated on the real corpus: highest recall with 0 false causes on 480 non-cause emails
MARGIN = 0.0


def _cos(a, b) -> float:
    return sum(x * y for x, y in zip(a, b)) / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)) or 1)


@lru_cache(maxsize=1)
def _proto_vectors():
    from app.rag.embed import _embed
    names = [(c, t) for c, ts in PROTOTYPES.items() for t in ts] + [("NEG", t) for t in NEGATIVES]
    vecs = _embed([t for _, t in names])
    return [(c, v) for (c, _), v in zip(names, vecs)]


def score(text: str, direction: str | None = None) -> tuple[str | None, float, float]:
    """(best cause or None, best cause similarity, margin over best negative).
    With a direction, only that direction's causes compete (an import job has no export permit)."""
    from app.analysis.causes import CAUSES
    from app.rag.embed import embed
    v = embed([text[:1000]])[0]
    best_c, best_s, best_n = None, -1.0, -1.0
    for c, pv in _proto_vectors():
        if c != "NEG" and direction and CAUSES[c].direction != direction:
            continue
        s = _cos(v, pv)
        if c == "NEG":
            best_n = max(best_n, s)
        elif s > best_s:
            best_c, best_s = c, s
    return best_c, best_s, best_s - best_n


def semantic_cause(text: str, direction: str | None = None, threshold: float = THRESHOLD,
                   margin: float = MARGIN) -> tuple[str, float] | None:
    c, s, m = score(text, direction)
    return (c, round(s, 3)) if c and s >= threshold and m >= margin else None


def main() -> None:
    """Calibrate on the REAL email corpus: positives = emails whose cause the patterns found,
    negatives = emails with no cause. Prints the best (threshold, margin) with zero false causes."""
    import re
    from sqlalchemy import select
    from app import models as M
    from app.analysis.signals import email_signals
    from app.db import SessionLocal
    from app.privacy.dictionary import build_masker
    from datetime import date
    with SessionLocal() as db:
        m = build_masker(db)
        emails = list(db.scalars(select(M.Email)))
    pos, neg = [], []
    for e in emails:
        body = re.split(r"\n\s*(Best regards|Regards|Thanks|Terima kasih)", e.body)[0]
        text = m.mask(f"{e.subject}\n{body}").text
        causes = {s.code for s in email_signals(e.subject, e.body, date(2026, 1, 1), "x", "x") if s.kind == "cause"}
        sc = score(text)
        (pos if causes else neg).append((causes, sc))
    best = None
    for t in [x / 100 for x in range(40, 76)]:
        for mg in [x / 100 for x in range(0, 11)]:
            fp = sum(1 for _, (c, s, mm) in neg if c and s >= t and mm >= mg)
            tp = sum(1 for cs, (c, s, mm) in pos if c in cs and s >= t and mm >= mg)
            wrong = sum(1 for cs, (c, s, mm) in pos if c and c not in cs and s >= t and mm >= mg)
            if fp == 0 and wrong == 0 and (best is None or tp > best[2]):
                best = (t, mg, tp)
    print(json.dumps({"emails": len(emails), "positives": len(pos), "negatives": len(neg),
                      "best_zero_false_threshold": best[0] if best else None, "margin": best[1] if best else None,
                      "positives_recovered": best[2] if best else 0}, indent=2))


if __name__ == "__main__":
    main()
