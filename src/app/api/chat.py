"""Staff chatbot endpoint (read-only)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.shipments import get_masker
from app.auth.audit import audit
from app.auth.links import sign_result_links
from app.auth.security import require
from app.chat.bot import answer
from app.db import get_db
from app.models import User
from app.privacy.masker import Masker

router = APIRouter(prefix="/api", tags=["chatbot"])


class ChatIn(BaseModel):
    message: str = Field(min_length=2, max_length=1000)


@router.post("/chat")
def chat(body: ChatIn, request: Request, user: User = Depends(require("chatbot:use")),
         db: Session = Depends(get_db), masker: Masker = Depends(get_masker)) -> dict:
    res = answer(db, user, body.message, masker)
    # message text is not logged (may contain personal data) - only its size and the outcome
    audit(db, user, "chat.ask", "chat", None, "success", request,
          {"q_len": len(body.message), "kind": res["kind"], "citations": len(res.get("citations", []))})
    db.commit()
    return sign_result_links(res, user.id)
