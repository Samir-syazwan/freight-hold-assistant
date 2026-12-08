"""Freight Hold Assistant - staff interface (Streamlit).

Run:  streamlit run src/ui/app.py   (API must be running on STAFF_API_URL, default http://127.0.0.1:8010)
Each role gets its own screens; the API re-checks every permission.
"""
from __future__ import annotations

import streamlit as st

import api
import view_admin
import view_chat
import view_dashboard
import view_docs
import view_inbox
import view_shipments

st.set_page_config(page_title="Freight Hold Assistant", page_icon="🚢", layout="wide")


def login_screen() -> None:
    st.title("Freight Hold Assistant")
    st.caption("Selat Bestari Logistics - staff sign-in")
    with st.form("login"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        ok = st.form_submit_button("Sign in", type="primary")
    if ok:
        try:
            r = api.post("/api/auth/login", json={"username": username.strip(), "password": password})
        except api.ApiError as e:
            st.error(e.detail)
            return
        st.session_state.token, st.session_state.user = r["token"], r["user"]
        n = r.get("notifications")
        if n and n["pending_review"]:
            st.session_state.flash = f"{n['pending_review']} drafted repl{'y' if n['pending_review'] == 1 else 'ies'} waiting for your review" + \
                                     (f" ({n['overdue']} overdue)" if n["overdue"] else "")
        st.rerun()


@st.fragment(run_every="30s")
def notifications() -> None:
    """Pending-review counter, refreshed every 30 seconds while staff work (README 4.5.1)."""
    if not api.can("tickets:read_assigned"):
        return
    try:
        n = api.get("/api/tickets/pending-count")
    except api.ApiError:
        return
    c1, c2 = st.columns(2)
    c1.metric("Waiting for review", n["pending_review"])
    c2.metric("Overdue", n["overdue"])
    st.caption(f"Manual replies needed: {n['manual']}")
    if n["pending_review"] and st.button("Open pending drafts", width="stretch"):
        st.session_state.inbox_status = "Pending review"
        st.switch_page(PAGES["inbox"])


def sidebar() -> None:
    u = st.session_state.user
    with st.sidebar:
        st.markdown(f"**{u['display_name']}**  \n`{u['role']}`")
        notifications()
        st.divider()
        if st.button("Sign out", width="stretch"):
            try:
                api.post("/api/auth/logout")
            except api.ApiError:
                pass
            st.session_state.clear()
            st.rerun()


if "token" not in st.session_state:
    login_screen()
    st.stop()

if msg := st.session_state.pop("flash", None):
    st.toast(msg, icon="📬")

PAGES = {}
if api.can("tickets:read_assigned"):
    PAGES["inbox"] = st.Page(view_inbox.render, title="Tickets", icon="📥", url_path="tickets", default=True)
if api.can("shipments:read"):
    PAGES["shipments"] = st.Page(view_shipments.render, title="Shipments", icon="🚢", url_path="shipments")
    PAGES["documents"] = st.Page(view_docs.render, title="Document review", icon="📑", url_path="documents")
if api.can("chatbot:use"):
    PAGES["chat"] = st.Page(view_chat.render, title="Assistant chat", icon="💬", url_path="chat",
                            default="inbox" not in PAGES and not api.can("users:manage"))
if api.can("tickets:read_all"):
    PAGES["dashboard"] = st.Page(view_dashboard.render, title="Supervisor dashboard", icon="📊", url_path="dashboard")
if api.can("users:manage"):
    PAGES["users"] = st.Page(view_admin.users, title="Users & roles", icon="👥", url_path="users", default=True)
if api.can("telegram:link"):
    PAGES["links"] = st.Page(view_admin.links, title="Telegram links", icon="🔗", url_path="links")
if api.can("procedures:manage"):
    PAGES["procedures"] = st.Page(view_admin.procedures, title="Procedures", icon="📄", url_path="procedures")
if api.can("audit:read_all") or api.can("audit:read_approvals"):
    PAGES["audit"] = st.Page(view_admin.audit_log, title="Audit log", icon="🧾", url_path="audit")

st.session_state._pages = PAGES   # lets views switch pages (e.g. ticket -> shipment)
sidebar()
st.navigation(list(PAGES.values())).run()
