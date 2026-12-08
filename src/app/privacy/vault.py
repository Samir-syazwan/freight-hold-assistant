"""Token vault: personal data -> opaque token, stored encrypted for staff re-identification.

Token = [TYPE_<10 hex of HMAC-SHA256(normalised value)>]. Deterministic, so the
same person gets the same token everywhere (useful for the AI and for caching),
but the token reveals nothing without the HMAC key. Originals are stored
Fernet-encrypted in `pii_vault`; only the re-identification path decrypts them.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import threading
from datetime import datetime, timezone

from cryptography.fernet import Fernet
from sqlalchemy import DateTime, String, Text, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.config import get_settings
from app.db import Base

TOKEN_RE = re.compile(r"\[([A-Z]+)_([0-9a-f]{10})\]")
PII_TYPES = ("PERSON", "ORG", "EMAIL", "PHONE", "ID", "ADDRESS", "REGNO", "CHAT", "BANK", "VEHICLE")


class VaultEntry(Base):
    __tablename__ = "pii_vault"
    __table_args__ = {"info": {"pii": True}}
    token: Mapped[str] = mapped_column(String(24), primary_key=True)
    pii_type: Mapped[str] = mapped_column(String(10))
    value_enc: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def _normalise(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip().casefold()


class Vault:
    """Collects tokens in memory; `flush` persists new ones in one statement."""

    def __init__(self, hmac_key: bytes | None = None, fernet_key: bytes | None = None):
        s = get_settings()
        hk = hmac_key or (s.pii_hmac_key.get_secret_value().encode() if s.pii_hmac_key else None)
        fk = fernet_key or (s.pii_vault_key.get_secret_value().encode() if s.pii_vault_key else None)
        if not hk or not fk:
            raise RuntimeError("PII_HMAC_KEY and PII_VAULT_KEY must be set in .env")
        self._hmac_key, self._fernet = hk, Fernet(fk)
        self._pending: dict[str, tuple[str, str]] = {}
        self._seen: dict[str, str] = {}  # token -> normalised value (collision guard)
        self._lock = threading.Lock()    # one masker/vault is shared by API threads (load test found a race)

    def token_for(self, value: str, pii_type: str) -> str:
        if pii_type not in PII_TYPES:
            raise ValueError(f"unknown PII type {pii_type}")
        norm = _normalise(value)
        digest = hmac.new(self._hmac_key, f"{pii_type}|{norm}".encode(), hashlib.sha256).hexdigest()
        token = f"[{pii_type}_{digest[:10]}]"
        with self._lock:
            prev = self._seen.get(token)
            if prev is not None and prev != norm:
                raise RuntimeError("token collision")  # ~1e-12 at this scale; fail loudly
            if prev is None:
                self._seen[token] = norm
                self._pending[token] = (pii_type, value.strip())
        return token

    def flush(self, db: Session) -> int:
        with self._lock:                  # take a snapshot; other threads may keep adding
            batch, self._pending = self._pending, {}
        if not batch:
            return 0
        now = datetime.now(timezone.utc)
        rows = [{"token": t, "pii_type": ty, "created_at": now,
                 "value_enc": self._fernet.encrypt(v.encode()).decode()}
                for t, (ty, v) in batch.items()]
        try:
            db.execute(pg_insert(VaultEntry).values(rows).on_conflict_do_nothing(index_elements=["token"]))
        except Exception:
            with self._lock:              # put them back so no token is lost
                for t, v in batch.items():
                    self._pending.setdefault(t, v)
            raise
        return len(rows)

    def reveal(self, db: Session, tokens: list[str]) -> dict[str, tuple[str, str]]:
        """token -> (type, original). Callers must enforce authorisation and audit."""
        if not tokens:
            return {}
        out = {}
        for e in db.scalars(select(VaultEntry).where(VaultEntry.token.in_(set(tokens)))):
            out[e.token] = (e.pii_type, self._fernet.decrypt(e.value_enc.encode()).decode())
        return out
