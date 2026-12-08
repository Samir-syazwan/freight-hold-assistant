"""Procedure register in the database (seeded once from PROCEDURE_REGISTER.csv).
Admin uploads add versions here; retrieval and file serving read from this table."""
from __future__ import annotations

import csv

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import ProcedureDoc


def sync_register(db: Session) -> int:
    """Insert register rows not yet in the table (never overwrites admin changes)."""
    folder = get_settings().company_files_dir / "procedures"
    known = set(db.scalars(select(ProcedureDoc.file)))
    added = 0
    with (folder / "PROCEDURE_REGISTER.csv").open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r["file"] in known:
                continue
            db.add(ProcedureDoc(doc_code=r["doc_code"], version=r["version"], title=r["title"],
                                effective_date=r["effective_date"], status=r["status"], file=r["file"],
                                path=str(folder / r["file"]), source="register"))
            added += 1
    return added


def procedure_rows(db: Session) -> list[ProcedureDoc]:
    sync_register(db)
    db.flush()
    return list(db.scalars(select(ProcedureDoc).order_by(ProcedureDoc.doc_code, ProcedureDoc.version)))
