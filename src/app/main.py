"""FastAPI entry point."""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.config import get_settings
from app import models  # noqa: F401  (registers all tables for init_db)
from app.db import db_ping, init_db

settings = get_settings()
logging.basicConfig(level=settings.log_level)
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        init_db()
    except Exception as exc:  # start anyway; /health reports the DB state
        log.error("Database init failed: %s", type(exc).__name__)
    yield


app = FastAPI(title="Freight Hold Assistant", version="0.1.0", lifespan=lifespan)

from app.api.admin import router as admin_router  # noqa: E402
from app.api.auth import router as auth_router  # noqa: E402
from app.api.chat import router as chat_router  # noqa: E402
from app.api.dashboard import router as dashboard_router  # noqa: E402
from app.api.doc_review import router as doc_review_router  # noqa: E402
from app.api.kb import router as kb_router  # noqa: E402
from app.api.shipments import router as shipments_router  # noqa: E402
from app.api.tickets import router as tickets_router  # noqa: E402

app.include_router(shipments_router)
app.include_router(kb_router)
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(tickets_router)
app.include_router(chat_router)
app.include_router(dashboard_router)
app.include_router(doc_review_router)


@app.get("/health")
def health() -> JSONResponse:
    db_ok = db_ping()
    return JSONResponse(
        status_code=200 if db_ok else 503,
        content={
            "status": "ok" if db_ok else "degraded",
            "database": "up" if db_ok else "down",
            "scenario_today": settings.scenario_today.isoformat(),
        },
    )
