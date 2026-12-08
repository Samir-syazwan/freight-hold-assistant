"""Short-lived signed links for cited PDFs.

A browser opening '.../file.pdf#page=3' cannot send a bearer token, so links handed to a
signed-in user carry ?u=<user id>&exp=<unix time>&sig=<HMAC>. The file endpoint re-checks
the user's role at access time, so a leaked link stops working when it expires or the
user loses the role.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from app.config import get_settings

LINK_TTL_SECONDS = 3600


def _sig(user_id: int, folder: str, file: str, exp: int) -> str:
    key = get_settings().app_secret_key.get_secret_value().encode()
    return hmac.new(key, f"{user_id}|{folder}|{file}|{exp}".encode(), hashlib.sha256).hexdigest()[:32]


def sign_link(url: str, user_id: int, ttl: int = LINK_TTL_SECONDS) -> str:
    parts = urlsplit(url)
    segs = parts.path.rstrip("/").split("/")          # /files/<folder>/<file>
    folder, file = segs[-2], segs[-1]
    from urllib.parse import unquote
    exp = int(time.time()) + ttl
    q = urlencode({"u": user_id, "exp": exp, "sig": _sig(user_id, folder, unquote(file), exp)})
    return urlunsplit((parts.scheme, parts.netloc, parts.path, q, parts.fragment))


def check_signature(user_id: int, folder: str, file: str, exp: int, sig: str) -> bool:
    return exp >= int(time.time()) and hmac.compare_digest(sig, _sig(user_id, folder, file, exp))


def sign_result_links(obj, user_id: int):
    """Recursively sign every 'link' field in a search/analysis result."""
    if isinstance(obj, dict):
        return {k: (sign_link(v, user_id) if k == "link" and isinstance(v, str) and "/files/" in v
                    else sign_result_links(v, user_id)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sign_result_links(x, user_id) for x in obj]
    return obj
