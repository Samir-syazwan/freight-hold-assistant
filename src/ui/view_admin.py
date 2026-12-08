"""Admin screens: users & roles, Telegram chat links, procedure documents, audit log."""
from __future__ import annotations

import datetime as dt

import streamlit as st

import api


def _try(fn, ok: str):
    try:
        fn()
        st.success(ok)
        st.rerun()
    except api.ApiError as e:
        st.error(e.detail)


def users() -> None:
    st.title("Users & roles")
    rows = api.get("/api/admin/users")
    st.dataframe(rows, hide_index=True, width="stretch")
    c1, c2 = st.columns(2)
    with c1.form("new_user", clear_on_submit=True):
        st.markdown("**Add user**")
        u = st.text_input("Username")
        n = st.text_input("Display name")
        e = st.text_input("Email (for reminders)")
        role = st.selectbox("Role", ["ops_exec", "supervisor", "admin"])
        pw = st.text_input("Initial password (min 10, letters + digits)", type="password")
        if st.form_submit_button("Create"):
            _try(lambda: api.post("/api/admin/users", json={"username": u, "display_name": n, "email": e or None,
                                                            "role": role, "password": pw}), "User created.")
    with c2.form("edit_user"):
        st.markdown("**Change role / disable / reset password**")
        target = st.selectbox("User", rows, format_func=lambda r: f"{r['username']} ({r['role']})")
        role = st.selectbox("New role", ["(keep)", "ops_exec", "supervisor", "admin"])
        active = st.selectbox("Active", ["(keep)", "yes", "no"])
        pw = st.text_input("New password (optional)", type="password")
        if st.form_submit_button("Save"):
            body = {}
            if role != "(keep)":
                body["role"] = role
            if active != "(keep)":
                body["is_active"] = active == "yes"
            if pw:
                body["password"] = pw
            _try(lambda: api.patch(f"/api/admin/users/{target['id']}", body), "Saved. The user's sessions were ended if needed.")


def links() -> None:
    st.title("Telegram chat links")
    st.caption("Only chats linked here receive shipment details, and only for their own customer (POL-02 s1).")
    rows = api.get("/api/admin/telegram-links")
    st.dataframe(rows, hide_index=True, width="stretch")
    c1, c2, c3 = st.columns(3)
    with c1.form("link"):
        chat = st.number_input("Chat id", min_value=1, step=1, format="%d")
        party = st.text_input("Customer party id (e.g. P1001)")
        if st.form_submit_button("Link chat"):
            _try(lambda: api.post("/api/admin/telegram-links", json={"chat_id": int(chat), "party_id": party.strip()}), "Linked.")
    with c2.form("unlink"):
        chat_u = st.selectbox("Chat to unlink", [r["chat_id"] for r in rows if r["active"]] or [0])
        if st.form_submit_button("Unlink"):
            _try(lambda: api.delete(f"/api/admin/telegram-links/{chat_u}"), "Unlinked.")
    with c3:
        st.markdown("**Import verified list**")
        if st.button("Import telegram_contacts.csv"):
            _try(lambda: api.post("/api/admin/telegram-links/import"), "Imported.")


def procedures() -> None:
    st.title("Procedure documents")
    rows = api.get("/api/admin/procedures")
    st.dataframe(rows, hide_index=True, width="stretch")
    with st.form("upload", clear_on_submit=True):
        st.markdown("**Upload a new version** (the current version becomes Superseded; the search index is rebuilt)")
        c1, c2, c3 = st.columns(3)
        code = c1.text_input("Document code", placeholder="SOP-IMP-04")
        ver = c2.text_input("Version", placeholder="4")
        eff = c3.date_input("Effective date", value=dt.date.today())
        title = st.text_input("Title")
        f = st.file_uploader("PDF (max 10 MB)", type=["pdf"])
        if st.form_submit_button("Upload") and f:
            _try(lambda: api.post("/api/admin/procedures", data={"doc_code": code, "version": ver, "title": title,
                                                                 "effective_date": eff.isoformat()},
                                  files={"file": (f.name, f.getvalue(), "application/pdf")}), "Uploaded - reindexing in the background.")


def audit_log() -> None:
    st.title("Audit log")
    action = st.text_input("Filter by action (e.g. ticket.approve, auth.login, access.denied)")
    a = api.get("/api/audit", limit=500, **({"action": action} if action else {}))
    (st.success if a["chain"]["ok"] else st.error)(
        f"Hash chain {'intact' if a['chain']['ok'] else 'BROKEN at entry ' + str(a['chain'].get('broken_at'))} - "
        f"{a['chain']['checked']} entries checked. The log is append-only (database trigger).")
    st.dataframe([{"Time": e["ts"][:19].replace("T", " "), "Actor": e["actor"] or "system", "Role": e["role"] or "",
                   "Action": e["action"], "Resource": e["resource"], "Outcome": e["outcome"], "Details": str(e["details"])[:120]}
                  for e in a["entries"]], hide_index=True, width="stretch")
