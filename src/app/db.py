"""Database engine, session factory and table creation."""
from collections.abc import Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

engine = create_engine(
    get_settings().database_url,
    pool_pre_ping=True,
    pool_size=20,          # load test: 20 concurrent staff exhausted 5+10 (see docs/load_and_resilience.md)
    max_overflow=20,
    pool_timeout=10,       # fail fast instead of hanging 30 s
    connect_args={"connect_timeout": 5},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    """Base class for all ORM models (added in later phases)."""


def init_db() -> None:
    """Create tables for all imported models and install the audit-log guard trigger."""
    Base.metadata.create_all(bind=engine)
    if "audit_log" in Base.metadata.tables:
        from app.auth.audit import install_guard
        with SessionLocal.begin() as db:
            install_guard(db)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def db_ping() -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False
