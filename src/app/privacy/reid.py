"""Re-identification for authorised staff: tokens -> real values, after the AI step.

The AI only ever sees tokens. Staff screens call `reidentify` on AI output so a
person reads real names. Identity numbers (type ID) are never re-identified on
this path. Callers must check the user's role and write an audit entry using
the returned token list (Phase 7 wires this to RBAC + audit log).
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app.privacy.vault import TOKEN_RE, Vault

STAFF_TYPES = frozenset({"PERSON", "ORG", "EMAIL", "PHONE"})
NEVER_REVEAL = frozenset({"ID"})


def reidentify(db: Session, vault: Vault, text: str,
               allowed_types: frozenset[str] = STAFF_TYPES) -> tuple[str, list[str]]:
    allowed = allowed_types - NEVER_REVEAL
    tokens = [m.group(0) for m in TOKEN_RE.finditer(text) if m.group(1) in allowed]
    values = vault.reveal(db, tokens)

    def repl(m):
        hit = values.get(m.group(0))
        return hit[1] if hit and m.group(1) in allowed else m.group(0)

    return TOKEN_RE.sub(repl, text), sorted(values)
