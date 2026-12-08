"""Structured-record masking with an allow-list policy (data minimisation).

Every field sent towards a model must be listed here. Unlisted fields are
dropped, so a new column can never leak by default.
  KEEP  - business data, no personal data
  TEXT  - free text, run through the masker
  ORG / PERSON / EMAIL - replaced by a vault token
  DOMAIN - email address reduced to its domain (sender organisation)
  DROP  - never leaves the database (NRIC, phone, address, ...)
"""
from __future__ import annotations

from typing import Any

from app.privacy.masker import Masker

KEEP, TEXT, ORG, PERSON, EMAIL, DOMAIN, DROP = "KEEP", "TEXT", "ORG", "PERSON", "EMAIL", "DOMAIN", "DROP"

POLICY: dict[str, dict[str, str]] = {
    "parties": {"party_id": KEEP, "name": ORG, "party_type": KEEP, "country": KEEP,
                "address": DROP, "reg_no": DROP, "nric": DROP, "contact_name": DROP,
                "phone": DROP, "email": DROP},
    "jobs": {"job_no": KEEP, "direction": KEEP, "customer_name_raw": DROP, "party_id": KEEP,
             "customer": ORG, "bl_no": KEEP, "carrier_code": KEEP, "vessel": KEEP,
             "eta_etd": KEEP, "status": KEEP},
    "containers": {"job_no": KEEP, "container_no": KEEP, "size_ft": KEEP, "type": KEEP,
                   "seal_no": KEEP, "discharge_date": KEEP, "gate_out_date": KEEP,
                   "gate_in_date": KEEP, "empty_return_date": KEEP},
    "charges": {"job_no": KEEP, "line_no": KEEP, "code": KEEP, "description": KEEP,
                "currency": KEEP, "amount": KEEP, "rate": KEEP, "amount_myr": KEEP,
                "invoice_no": KEEP, "posted_date": KEEP},
    "customs_declarations": {"job_no": KEEP, "form_type": KEEP, "form_no": KEEP,
                             "submit_date": KEEP, "status": KEEP, "approval_date": KEEP,
                             "hs_code": KEEP, "cif_myr": KEEP, "duty_myr": KEEP},
    "permits": {"job_no": KEEP, "permit_type": KEEP, "permit_no": KEEP, "applied_date": KEEP,
                "approved_date": KEEP, "status": KEEP},
    "tracker_entries": {"sheet": KEEP, "row_no": KEEP, "job_no": KEEP, "customer_name": ORG,
                        "bl_no": KEEP, "containers": KEEP, "eta_etd": KEEP, "cutoff_date": KEEP,
                        "status": TEXT, "remarks": TEXT, "pic": PERSON, "cust_contact": DROP},
    "emails": {"id": KEEP, "file_name": KEEP, "sent_at": KEEP, "from_name": PERSON,
               "from_addr": DOMAIN, "to_addrs": DOMAIN, "to_names": DROP,
               "subject": TEXT, "body": TEXT},
}


# Domains that say which kind of organisation wrote (internal, carrier agent,
# customs, generic mail) and carry no personal name. Every other domain (e.g. a
# sole proprietor's own domain) is replaced by an ORG token.
SAFE_DOMAIN_WORDS = ("selatbestari", "meridian", "orchid", "pelican", "tanjung",
                     "customs", "kastam", "port", "terminal")
GENERIC_DOMAINS = {"mail.example", "misc.example"}


def _domain(value: str, masker: Masker) -> str:
    out = set()
    for a in value.split(","):
        if "@" not in a:
            continue
        d = a.strip().rsplit("@", 1)[-1].lower()
        safe = d in GENERIC_DOMAINS or any(w in d.split(".")[0] for w in SAFE_DOMAIN_WORDS)
        out.add(d if safe else masker.vault.token_for(d, "ORG"))
    return ", ".join(sorted(out))


def mask_record(table: str, row: dict[str, Any], masker: Masker) -> dict[str, Any]:
    policy = POLICY.get(table)
    if policy is None:
        raise KeyError(f"No privacy policy for table {table!r}; refusing to mask unknown data")
    out: dict[str, Any] = {}
    for key, val in row.items():
        rule = policy.get(key, DROP)
        if rule == DROP:
            continue
        if val is None or rule == KEEP:
            out[key] = val
        elif rule == TEXT:
            out[key] = masker.mask(str(val)).text
        elif rule == DOMAIN:
            out[key] = _domain(str(val), masker)
        else:  # ORG / PERSON / EMAIL token
            out[key] = masker.vault.token_for(str(val), rule)
    return out


def mask_job(job: dict, party_name: str | None, masker: Masker) -> dict:
    """Job list names are truncated; tokenise the full party name instead."""
    row = dict(job)
    row["customer"] = party_name
    return mask_record("jobs", row, masker)
