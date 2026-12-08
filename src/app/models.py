"""ORM models. Tables holding personal data are tagged info={"pii": True}
so the privacy gateway (Phase 3) can find them."""
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    ARRAY, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, String, Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Party(Base):
    __tablename__ = "parties"
    __table_args__ = {"info": {"pii": True}}
    party_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    party_type: Mapped[str | None] = mapped_column(String(20))
    country: Mapped[str | None] = mapped_column(String(4))
    address: Mapped[str | None] = mapped_column(Text)
    reg_no: Mapped[str | None] = mapped_column(String(40))
    nric: Mapped[str | None] = mapped_column(String(20))
    contact_name: Mapped[str | None] = mapped_column(String(200))
    phone: Mapped[str | None] = mapped_column(String(40))
    email: Mapped[str | None] = mapped_column(String(200))


class Job(Base):
    __tablename__ = "jobs"
    job_no: Mapped[str] = mapped_column(String(10), primary_key=True)
    direction: Mapped[str] = mapped_column(String(6))
    customer_name_raw: Mapped[str] = mapped_column(String(60))
    party_id: Mapped[str | None] = mapped_column(ForeignKey("parties.party_id"))
    bl_no: Mapped[str | None] = mapped_column(String(14), index=True)
    carrier_code: Mapped[str | None] = mapped_column(String(4))
    vessel: Mapped[str | None] = mapped_column(String(60))
    eta_etd: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str | None] = mapped_column(String(4))


class Container(Base):
    __tablename__ = "containers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_no: Mapped[str] = mapped_column(ForeignKey("jobs.job_no"), index=True)
    container_no: Mapped[str] = mapped_column(String(11), index=True)
    container_raw: Mapped[str] = mapped_column(String(20))
    check_digit_ok: Mapped[bool] = mapped_column(Boolean)
    size_ft: Mapped[int | None] = mapped_column(Integer)
    type: Mapped[str | None] = mapped_column(String(4))
    seal_no: Mapped[str | None] = mapped_column(String(20))
    discharge_date: Mapped[date | None] = mapped_column(Date)
    gate_out_date: Mapped[date | None] = mapped_column(Date)
    gate_in_date: Mapped[date | None] = mapped_column(Date)
    empty_return_date: Mapped[date | None] = mapped_column(Date)


class Charge(Base):
    __tablename__ = "charges"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_no: Mapped[str] = mapped_column(ForeignKey("jobs.job_no"), index=True)
    line_no: Mapped[int] = mapped_column(Integer)
    code: Mapped[str] = mapped_column(String(6))
    description: Mapped[str | None] = mapped_column(String(120))
    currency: Mapped[str] = mapped_column(String(3))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    rate: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    amount_myr: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    invoice_no: Mapped[str | None] = mapped_column(String(20))
    posted_date: Mapped[date | None] = mapped_column(Date)


class CustomsDeclaration(Base):
    __tablename__ = "customs_declarations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_no: Mapped[str] = mapped_column(ForeignKey("jobs.job_no"), index=True)
    form_type: Mapped[str] = mapped_column(String(4))
    form_no: Mapped[str | None] = mapped_column(String(30))
    submit_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str | None] = mapped_column(String(6))
    approval_date: Mapped[date | None] = mapped_column(Date)
    hs_code: Mapped[str | None] = mapped_column(String(10))
    cif_myr: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    duty_myr: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))


class Permit(Base):
    __tablename__ = "permits"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_no: Mapped[str] = mapped_column(ForeignKey("jobs.job_no"), index=True)
    permit_type: Mapped[str] = mapped_column(String(80))
    permit_no: Mapped[str | None] = mapped_column(String(20))
    applied_date: Mapped[date | None] = mapped_column(Date)
    approved_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str | None] = mapped_column(String(6))


class TrackerEntry(Base):
    __tablename__ = "tracker_entries"
    __table_args__ = {"info": {"pii": True}}  # PIC and customer contact names/phones
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sheet: Mapped[str] = mapped_column(String(40))
    row_no: Mapped[int] = mapped_column(Integer)
    job_no: Mapped[str | None] = mapped_column(ForeignKey("jobs.job_no"), index=True)
    customer_name: Mapped[str | None] = mapped_column(String(200))
    bl_no: Mapped[str | None] = mapped_column(String(14))
    containers: Mapped[list[str]] = mapped_column(ARRAY(String(11)), default=list)
    eta_etd: Mapped[date | None] = mapped_column(Date)
    eta_raw: Mapped[str | None] = mapped_column(String(40))
    cutoff_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str | None] = mapped_column(String(40))
    remarks: Mapped[str | None] = mapped_column(Text)
    pic: Mapped[str | None] = mapped_column(String(120))
    cust_contact: Mapped[str | None] = mapped_column(String(200))


class Email(Base):
    __tablename__ = "emails"
    __table_args__ = {"info": {"pii": True}}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_name: Mapped[str] = mapped_column(String(40), unique=True)
    message_id: Mapped[str | None] = mapped_column(String(200))
    in_reply_to: Mapped[str | None] = mapped_column(String(200))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    from_name: Mapped[str | None] = mapped_column(String(200))
    from_addr: Mapped[str | None] = mapped_column(String(200))
    to_addrs: Mapped[str | None] = mapped_column(Text)
    to_names: Mapped[str | None] = mapped_column(Text)
    subject: Mapped[str] = mapped_column(Text)
    body: Mapped[str] = mapped_column(Text)


class EmailLink(Base):
    """A job/B-L/container reference found in an email, resolved to a job where possible."""
    __tablename__ = "email_links"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email_id: Mapped[int] = mapped_column(ForeignKey("emails.id", ondelete="CASCADE"), index=True)
    ref_type: Mapped[str] = mapped_column(String(10))
    ref_value: Mapped[str] = mapped_column(String(14))
    job_no: Mapped[str | None] = mapped_column(ForeignKey("jobs.job_no"), index=True)
    # True when the email's references disagree (e.g. subject job no. vs containers);
    # such emails must not be used as evidence without review.
    conflict: Mapped[bool] = mapped_column(Boolean, default=False)


class RefCarrierTariff(Base):
    __tablename__ = "ref_carrier_tariffs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    carrier_code: Mapped[str] = mapped_column(String(4), index=True)
    carrier: Mapped[str] = mapped_column(String(60))
    import_combined_free_days: Mapped[int] = mapped_column(Integer)
    export_empty_detention_free_days: Mapped[int] = mapped_column(Integer)
    tier_days: Mapped[int | None] = mapped_column(Integer)  # None = "thereafter"
    rate_20ft: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    rate_40ft: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    valid_from: Mapped[date] = mapped_column(Date)


class RefStorageRule(Base):
    __tablename__ = "ref_storage_rules"
    rule: Mapped[str] = mapped_column(String(40), primary_key=True)
    source_text: Mapped[str] = mapped_column(Text)
    free_days: Mapped[int] = mapped_column(Integer)
    rate_20ft: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    rate_40ft: Mapped[Decimal] = mapped_column(Numeric(10, 2))


class RefHsCode(Base):
    __tablename__ = "ref_hs_codes"
    hs_code: Mapped[str] = mapped_column(String(10), primary_key=True)
    description: Mapped[str] = mapped_column(String(120))
    direction: Mapped[str] = mapped_column(String(6))
    permit_required: Mapped[str | None] = mapped_column(String(120))


class RefTerminal(Base):
    __tablename__ = "ref_terminals"
    code: Mapped[str] = mapped_column(String(6), primary_key=True)
    name: Mapped[str] = mapped_column(String(80))


class DataIssue(Base):
    """Data-quality and linking problems found during ingestion."""
    __tablename__ = "data_issues"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(60))
    ref: Mapped[str | None] = mapped_column(String(60))
    issue: Mapped[str] = mapped_column(Text)


# Registers the vault table with Base.metadata (privacy/vault.py imports db, not models).
from app.privacy.vault import VaultEntry  # noqa: E402,F401


# --- Phase 4: documents -------------------------------------------------------
from sqlalchemy import Float, UniqueConstraint  # noqa: E402
from sqlalchemy.dialects.postgresql import JSONB  # noqa: E402


class DocumentPage(Base):
    """Cached page text (text layer or OCR) with line boxes. Raw text: contains PII."""
    __tablename__ = "document_pages"
    __table_args__ = (UniqueConstraint("file_sha256", "page_no"), {"info": {"pii": True}})
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_name: Mapped[str] = mapped_column(String(80), index=True)
    file_sha256: Mapped[str] = mapped_column(String(64))
    page_no: Mapped[int] = mapped_column(Integer)
    method: Mapped[str] = mapped_column(String(6))
    rotation: Mapped[int] = mapped_column(Integer, default=0)
    dpi: Mapped[int | None] = mapped_column(Integer)
    mean_conf: Mapped[float] = mapped_column(Float)
    page_json: Mapped[dict] = mapped_column(JSONB)


class Document(Base):
    """One logical document (a bundle PDF yields several). `fields` is raw (local only);
    `masked_text` is the only text allowed towards a model."""
    __tablename__ = "documents"
    __table_args__ = {"info": {"pii": True}}
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    file_name: Mapped[str] = mapped_column(String(80), index=True)
    file_sha256: Mapped[str] = mapped_column(String(64))
    page_from: Mapped[int] = mapped_column(Integer)
    page_to: Mapped[int] = mapped_column(Integer)
    doc_type: Mapped[str] = mapped_column(String(10), index=True)
    method: Mapped[str] = mapped_column(String(6))
    mean_conf: Mapped[float] = mapped_column(Float)
    job_no: Mapped[str | None] = mapped_column(ForeignKey("jobs.job_no"), index=True)
    link_method: Mapped[str | None] = mapped_column(String(40))
    link_conflict: Mapped[bool] = mapped_column(Boolean, default=False)
    link_note: Mapped[str | None] = mapped_column(Text)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, default=False)  # ID card: quarantined
    fields: Mapped[dict] = mapped_column(JSONB)
    masked_text: Mapped[str] = mapped_column(Text)


class DocumentMismatch(Base):
    __tablename__ = "document_mismatches"
    __table_args__ = {"info": {"pii": True}}  # values may hold party names (raw)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_no: Mapped[str] = mapped_column(ForeignKey("jobs.job_no"), index=True)
    check: Mapped[str] = mapped_column(String(20))
    verdict: Mapped[str] = mapped_column(String(16))
    doc_a: Mapped[int | None] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    field_a: Mapped[str] = mapped_column(String(30))
    value_a: Mapped[str | None] = mapped_column(Text)
    value_a_masked: Mapped[str | None] = mapped_column(Text)
    doc_b: Mapped[int | None] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"))
    field_b: Mapped[str] = mapped_column(String(30))
    value_b: Mapped[str | None] = mapped_column(Text)
    value_b_masked: Mapped[str | None] = mapped_column(Text)


# --- Phase 6: knowledge base (masked chunks; same text as in the vector index) ----------
class KbChunk(Base):
    __tablename__ = "kb_chunks"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), index=True)        # procedure | case
    doc_code: Mapped[str] = mapped_column(String(20), index=True)
    title: Mapped[str] = mapped_column(String(120))
    version: Mapped[str | None] = mapped_column(String(4))
    status: Mapped[str] = mapped_column(String(14), index=True)      # Current | Superseded | Closed case
    file: Mapped[str] = mapped_column(String(80))
    section: Mapped[str] = mapped_column(String(4))
    section_title: Mapped[str] = mapped_column(String(120))
    page: Mapped[int] = mapped_column(Integer)
    quality: Mapped[str] = mapped_column(String(30), default="ok")   # cases: ok | incomplete | bad_practice
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    masked_text: Mapped[str] = mapped_column(Text)


# --- Phase 7: staff, sessions, audit, procedure register -----------------------------------
from sqlalchemy import BigInteger  # noqa: E402


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(80))
    email: Mapped[str | None] = mapped_column(String(120))        # for reminder emails (Phase 9)
    role: Mapped[str] = mapped_column(String(20))                  # ops_exec | supervisor | admin
    password_hash: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    failed_logins: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class StaffSession(Base):
    """Opaque bearer tokens; only the SHA-256 of the token is stored (revocable server-side)."""
    __tablename__ = "staff_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class AuditLog(Base):
    """Append-only (DB trigger blocks UPDATE/DELETE) and hash-chained (tamper-evident).
    `details` must never contain personal data - ids and codes only."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, index=True)
    actor_username: Mapped[str | None] = mapped_column(String(40))
    actor_role: Mapped[str | None] = mapped_column(String(20))
    action: Mapped[str] = mapped_column(String(60), index=True)
    resource_type: Mapped[str | None] = mapped_column(String(40))
    resource_id: Mapped[str | None] = mapped_column(String(80))
    outcome: Mapped[str] = mapped_column(String(12))               # success | denied | failure
    ip: Mapped[str | None] = mapped_column(String(45))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    entry_hash: Mapped[str] = mapped_column(String(64))


class ProcedureDoc(Base):
    """Application copy of PROCEDURE_REGISTER.csv; admins add new versions here."""
    __tablename__ = "procedure_docs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    doc_code: Mapped[str] = mapped_column(String(20), index=True)
    version: Mapped[str] = mapped_column(String(4))
    title: Mapped[str] = mapped_column(String(120))
    effective_date: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(12))                 # Current | Superseded
    file: Mapped[str] = mapped_column(String(120), unique=True)
    path: Mapped[str] = mapped_column(String(300))                  # absolute path on this machine
    source: Mapped[str] = mapped_column(String(10))                 # register | upload
    uploaded_by: Mapped[int | None] = mapped_column(Integer)
    sha256: Mapped[str | None] = mapped_column(String(64))


# --- Phase 8: Telegram, tickets, outbox ----------------------------------------------------
from sqlalchemy import CheckConstraint  # noqa: E402

TICKET_STATUSES = ("New", "Pending review", "Manual reply needed", "Approved", "Sent", "Rejected", "Closed")


class TelegramLink(Base):
    """Which Telegram chat belongs to which customer (party). Set by an admin."""
    __tablename__ = "telegram_links"
    __table_args__ = {"info": {"pii": True}}
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    party_id: Mapped[str] = mapped_column(ForeignKey("parties.party_id"), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    linked_by: Mapped[int | None] = mapped_column(Integer)
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TelegramState(Base):
    """Polling offset (survives restarts)."""
    __tablename__ = "telegram_state"
    key: Mapped[str] = mapped_column(String(30), primary_key=True)
    value: Mapped[str] = mapped_column(String(60))


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        # A ticket can only be Sent/Approved if a person approved it.
        CheckConstraint("status NOT IN ('Approved','Sent') OR approved_by IS NOT NULL", name="ck_ticket_approved_by"),
        CheckConstraint("status IN ('New','Pending review','Manual reply needed','Approved','Sent','Rejected','Closed')",
                        name="ck_ticket_status"),
        {"info": {"pii": True}},
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    update_id: Mapped[int] = mapped_column(BigInteger, unique=True)     # Telegram update -> at most one ticket
    chat_id: Mapped[int] = mapped_column(BigInteger, index=True)
    message_id: Mapped[int | None] = mapped_column(BigInteger)
    party_id: Mapped[str | None] = mapped_column(String(16))
    linked: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(24), index=True, default="New")
    intent: Mapped[str | None] = mapped_column(String(30))
    job_no: Mapped[str | None] = mapped_column(String(10), index=True)
    assigned_to: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)
    text_raw: Mapped[str] = mapped_column(Text)                         # customer text (local only)
    text_masked: Mapped[str] = mapped_column(Text)                      # the only version given to the AI
    injection_flag: Mapped[bool] = mapped_column(Boolean, default=False)
    draft_text: Mapped[str | None] = mapped_column(Text)                # masked (tokens)
    draft_sources: Mapped[list] = mapped_column(JSONB, default=list)
    draft_meta: Mapped[dict] = mapped_column(JSONB, default=dict)       # prompt version, model, validation, fallback
    context: Mapped[dict] = mapped_column(JSONB, default=dict)          # evidence summary + similar cases (for reviewer)
    manual_reason: Mapped[str | None] = mapped_column(Text)
    final_text: Mapped[str | None] = mapped_column(Text)                # approved text (masked tokens)
    edited: Mapped[bool] = mapped_column(Boolean, default=False)
    edit_diff: Mapped[str | None] = mapped_column(Text)
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejected_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reject_reason: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    pending_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)  # for reminders (Phase 9)
    version: Mapped[int] = mapped_column(Integer, default=1)            # optimistic locking for reviewers


class TicketEvent(Base):
    """Ticket history: who did what, when (reviewers and supervisors read this)."""
    __tablename__ = "ticket_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    actor_id: Mapped[int | None] = mapped_column(Integer)   # None = system / agent
    event: Mapped[str] = mapped_column(String(30))
    from_status: Mapped[str | None] = mapped_column(String(24))
    to_status: Mapped[str | None] = mapped_column(String(24))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)


class Outbox(Base):
    """Approved replies waiting to be sent. One row per ticket -> never answered twice."""
    __tablename__ = "outbox"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), unique=True)
    chat_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(10), default="pending")   # pending | sending | sent | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(200))
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --- Phase 9: review reminders -------------------------------------------------------------
class TicketReminder(Base):
    """One reminder per ticket (unique) - stored in the DB, so restarts never re-send or forget."""
    __tablename__ = "ticket_reminders"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id", ondelete="CASCADE"), unique=True)
    status: Mapped[str] = mapped_column(String(10), default="pending")    # pending | sending | sent | failed
    recipients: Mapped[int] = mapped_column(Integer, default=0)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --- Phase 11: AI tracing ------------------------------------------------------------------
class AiTrace(Base):
    """One row per model call: prompt version + hash, model, input hash (never the text),
    tokens, latency, outcome and validation result. No personal data."""
    __tablename__ = "ai_traces"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    model: Mapped[str | None] = mapped_column(String(60))
    prompt_version: Mapped[str | None] = mapped_column(String(40), index=True)
    prompt_sha: Mapped[str | None] = mapped_column(String(16))
    input_sha: Mapped[str | None] = mapped_column(String(16))
    outcome: Mapped[str] = mapped_column(String(16), index=True)   # ok | invalid | error | busy | circuit_open
    error: Mapped[str | None] = mapped_column(String(80))
    validation_errors: Mapped[list] = mapped_column(JSONB, default=list)
    tokens_in: Mapped[int | None] = mapped_column(Integer)
    tokens_out: Mapped[int | None] = mapped_column(Integer)
    seconds: Mapped[float | None] = mapped_column(Float)
    ticket_id: Mapped[int | None] = mapped_column(Integer, index=True)
