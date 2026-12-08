"""Minimal Telegram Bot API client. TELEGRAM_API_BASE switches between the local simulator
and api.telegram.org; the token comes from .env and is never logged (httpx request logging
is silenced because Bot API URLs contain the token)."""
from __future__ import annotations

import logging

import httpx

from app.config import get_settings

logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class TelegramError(RuntimeError):
    pass


def _url(method: str) -> str:
    s = get_settings()
    return f"{s.telegram_api_base.rstrip('/')}/bot{s.telegram_bot_token.get_secret_value()}/{method}"


def _call(method: str, payload: dict, timeout: float) -> dict:
    try:
        r = httpx.post(_url(method), json=payload, timeout=timeout)
        data = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise TelegramError(f"{method} failed: {type(exc).__name__}") from None   # no URL (token) in message
    if not data.get("ok"):
        raise TelegramError(f"{method} rejected: {str(data.get('description', ''))[:120]}")
    return data["result"]


def get_updates(offset: int | None, timeout: int = 10) -> list[dict]:
    payload = {"timeout": timeout, "allowed_updates": ["message"]}
    if offset is not None:
        payload["offset"] = offset
    return _call("getUpdates", payload, timeout + 10)


def send_message(chat_id: int, text: str) -> dict:
    return _call("sendMessage", {"chat_id": chat_id, "text": text[:4000]}, 20)


def get_me() -> dict:
    return _call("getMe", {}, 10)
