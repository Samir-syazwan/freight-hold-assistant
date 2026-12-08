"""Read-only staff assistant: procedures & closed cases with citations, ticket status within role."""
from __future__ import annotations

import streamlit as st

import api


def _show(r: dict) -> None:
    st.markdown(r["answer"])
    if r.get("citations"):
        st.markdown("**Sources:** " + " · ".join(
            f"[{c['doc_code']} v{c['version']} s{c['section']} {c['section_title']}, p.{c['page']}]({c['link']})" for c in r["citations"]))
    if r.get("cases"):
        with st.expander("Similar closed cases - history only, not rules or evidence"):
            for c in r["cases"]:
                st.markdown(f"**[{c['case_id']}]({c['link']})** · quality: {c['quality']}")
                for w in c["warnings"]:
                    st.warning(w)
                if c.get("cause"):
                    st.caption(f"Cause found: {c['cause']}")
                if c.get("action"):
                    st.caption(f"Action taken: {c['action']}")


def render() -> None:
    st.title("Assistant chat")
    st.caption("Ask about current procedures, closed cases or tickets. The assistant only reads - it cannot approve or send anything.")
    hist = st.session_state.setdefault("chat", [])
    for role, content in hist:
        with st.chat_message(role):
            _show(content) if role == "assistant" else st.markdown(content)
    if q := st.chat_input("e.g. Who pays D&D during a customs examination?  /  Which tickets are overdue?"):
        hist.append(("user", q))
        with st.chat_message("user"):
            st.markdown(q)
        with st.chat_message("assistant"):
            with st.spinner("Searching procedures..."):
                try:
                    r = api.post("/api/chat", json={"message": q})
                except api.ApiError as e:
                    r = {"answer": f"Error: {e.detail}"}
            _show(r)
        hist.append(("assistant", r))
