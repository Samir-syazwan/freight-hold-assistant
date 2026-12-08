"""Phase 10: every staff screen renders for its role (Streamlit AppTest against the running API).
Read-only: no approve/reject/send actions. Skipped when the API is not running on STAFF_API_URL."""
import os
import sys
from pathlib import Path

import httpx
import pytest

API = os.environ.get("STAFF_API_URL", "http://127.0.0.1:8010")
UI = Path(__file__).resolve().parents[1] / "src" / "ui"


def _api_up() -> bool:
    try:
        return httpx.get(API + "/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


pytestmark = pytest.mark.skipif(not _api_up(), reason="API not running on STAFF_API_URL")

ROLE_PAGES = {
    "ops_exec": [("view_inbox", "render"), ("view_shipments", "render"), ("view_chat", "render"), ("view_docs", "render")],
    "supervisor": [("view_inbox", "render"), ("view_dashboard", "render"), ("view_admin", "audit_log")],
    "admin": [("view_admin", "users"), ("view_admin", "links"), ("view_admin", "procedures"), ("view_admin", "audit_log")],
}


def _app(code: str, staff_headers, role: str, **state):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_string(f"import sys; sys.path.insert(0, r'{UI}')\n" + code, default_timeout=180)
    tok = staff_headers(role)["Authorization"].split()[1]
    me = httpx.get(API + "/api/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()
    at.session_state["token"], at.session_state["user"] = tok, me
    for k, v in state.items():
        at.session_state[k] = v
    return at.run()


@pytest.mark.parametrize("role,mod,fn", [(r, m, f) for r, pages in ROLE_PAGES.items() for m, f in pages])
def test_page_renders_for_role(staff_headers, role, mod, fn):
    at = _app(f"import {mod} as m\nm.{fn}()\n", staff_headers, role, shipment_ref="IM260001")
    assert not at.exception, [e.value for e in at.exception]
    assert at.title


def test_admin_forced_onto_shipments_is_refused_by_api(staff_headers):
    at = _app("import view_shipments as m\nm.render()\n", staff_headers, "admin", shipment_ref="IM260001")
    assert any("not allowed" in e.value for e in at.error)


def test_app_shell_navigation(staff_headers):
    from streamlit.testing.v1 import AppTest
    for role, expect_counter in (("ops_exec", True), ("admin", False)):
        at = AppTest.from_file(str(UI / "app.py"), default_timeout=180)
        tok = staff_headers(role)["Authorization"].split()[1]
        at.session_state["token"] = tok
        at.session_state["user"] = httpx.get(API + "/api/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()
        at.run()
        assert not at.exception, [e.value for e in at.exception]
        assert bool(at.sidebar.metric) == expect_counter   # pending-review counter only for ticket roles
