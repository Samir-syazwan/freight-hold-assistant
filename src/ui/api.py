"""HTTP client for the staff UI. The UI holds only the session token; every permission is
enforced by the API (the UI never imports backend code or touches the database)."""
from __future__ import annotations

import os

import httpx
import streamlit as st

API = os.environ.get("STAFF_API_URL", "http://127.0.0.1:8010")


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def _headers() -> dict:
    tok = st.session_state.get("token")
    return {"Authorization": f"Bearer {tok}"} if tok else {}


def _handle(r: httpx.Response):
    if r.status_code == 401 and st.session_state.get("token"):
        st.session_state.clear()          # session expired or revoked -> back to sign-in
        st.rerun()
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text
        if isinstance(detail, list):        # pydantic validation errors
            detail = "; ".join(str(d.get("msg")) for d in detail)
        raise ApiError(r.status_code, str(detail))
    return r.json()


def get(path: str, **params):
    return _handle(httpx.get(API + path, headers=_headers(), params=params or None, timeout=120))


def post(path: str, json: dict | None = None, data: dict | None = None, files: dict | None = None):
    return _handle(httpx.post(API + path, headers=_headers(), json=json, data=data, files=files, timeout=300))


def patch(path: str, json: dict):
    return _handle(httpx.patch(API + path, headers=_headers(), json=json, timeout=60))


def delete(path: str):
    return _handle(httpx.delete(API + path, headers=_headers(), timeout=60))


def reveal(text: str | None, purpose: str) -> str:
    """Staff-only re-identification through the audited API (ID numbers stay masked)."""
    if not text:
        return text or ""
    try:
        return post("/api/reidentify", json={"text": text, "purpose": purpose})["text"]
    except ApiError:
        return text


def can(perm: str) -> bool:
    return perm in st.session_state.get("user", {}).get("permissions", [])
