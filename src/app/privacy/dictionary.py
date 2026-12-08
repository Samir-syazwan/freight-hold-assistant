"""Build the masker's dictionary of known identities from local sources only."""
from __future__ import annotations

import csv
import re
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models as M
from app.config import get_settings
from app.privacy.masker import PHONE_RE, Masker
from app.privacy.vault import Vault


def split_contact(cell: str | None) -> tuple[str | None, list[str]]:
    """'Zed Example Person 012-345 6789' -> ('Zed Example Person', ['012-345 6789'])."""
    if not cell:
        return None, []
    phones = PHONE_RE.findall(cell)
    name = PHONE_RE.sub("", cell).strip(" ,;-") or None
    return name, phones


def read_telegram_contacts(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def build_masker(db: Session, vault: Vault | None = None) -> Masker:
    m = Masker(vault or Vault())
    for p in db.scalars(select(M.Party)):
        m.add_org(p.name)
        m.add_person(p.contact_name)
        m.add(p.phone, "PHONE")
        m.add(p.email, "EMAIL")
        m.add(p.nric, "ID")
        m.add_address(p.address)
        m.add(p.reg_no, "REGNO")
    for frm, to_names in db.execute(select(M.Email.from_name, M.Email.to_names)):
        m.add_person(frm)
        for n in (to_names or "").split(";"):
            m.add_person(n.strip())
    for pic, contact in db.execute(select(M.TrackerEntry.pic, M.TrackerEntry.cust_contact)):
        m.add_person(pic)
        name, phones = split_contact(contact)
        m.add_person(name)
        for ph in phones:
            m.add(ph, "PHONE")
    for r in read_telegram_contacts(get_settings().company_files_dir / "telegram_contacts.csv"):
        m.add_org(r.get("company"))
        m.add_person(r.get("contact_name"))
        m.add(r.get("phone"), "PHONE")
        m.add(r.get("chat_id"), "CHAT")
    return m


def known_pii_values(db: Session) -> dict[str, set[str]]:
    """Ground-truth PII values per type, for the leak test (built independently of the masker)."""
    out: dict[str, set[str]] = {k: set() for k in ("PERSON", "ORG", "EMAIL", "PHONE", "ID", "ADDRESS", "REGNO")}

    def put(t, v):
        if v and str(v).strip():
            out[t].add(re.sub(r"\s+", " ", str(v)).strip())

    for p in db.scalars(select(M.Party)):
        put("ORG", p.name); put("PERSON", p.contact_name); put("PHONE", p.phone)
        put("EMAIL", p.email); put("ID", p.nric); put("ADDRESS", p.address); put("REGNO", p.reg_no)
    for e in db.scalars(select(M.Email)):
        put("PERSON", e.from_name); put("EMAIL", e.from_addr)
        for n in (e.to_names or "").split(";"):
            put("PERSON", n)
        for a in (e.to_addrs or "").split(","):
            put("EMAIL", a)
    for t in db.scalars(select(M.TrackerEntry)):
        put("PERSON", t.pic)
        name, phones = split_contact(t.cust_contact)
        put("PERSON", name)
        for ph in phones:
            put("PHONE", ph)
    for r in read_telegram_contacts(get_settings().company_files_dir / "telegram_contacts.csv"):
        put("ORG", r.get("company")); put("PERSON", r.get("contact_name")); put("PHONE", r.get("phone"))
    return out
