"""Supervisor dashboard: volumes, response times, draft vs manual, common causes, approval history."""
from __future__ import annotations

import streamlit as st

import api


def render() -> None:
    st.title("Supervisor dashboard")
    d = api.get("/api/dashboard")
    c = st.columns(5)
    c[0].metric("Tickets", d["tickets_total"])
    c[1].metric("Drafted by AI", d["drafted"])
    c[2].metric("Manual hand-over", d["manual"])
    c[3].metric("Edited before approval", d["edited_before_approval"])
    med = d["minutes_received_to_sent"]["median"]
    c[4].metric("Median minutes to reply", med if med is not None else "-")
    l, r = st.columns(2)
    with l:
        st.markdown("**Tickets by status**")
        st.bar_chart(d["by_status"], horizontal=True)
        st.markdown("**Why tickets needed a person**")
        st.bar_chart(d["manual_reasons"] or {"none": 0}, horizontal=True)
    with r:
        st.markdown("**Most common causes - all shipments**")
        st.bar_chart(d["shipment_causes"], horizontal=True)
        st.markdown("**Causes behind customer tickets**")
        st.bar_chart(d["ticket_causes"] or {"none": 0}, horizontal=True)
    st.divider()
    st.subheader("Who approved what")
    a = api.get("/api/audit", limit=200)
    st.caption(f"Audit chain intact: {a['chain']['ok']} ({a['chain']['checked']} entries checked)")
    rows = [{"Time": e["ts"][:16].replace("T", " "), "Who": e["actor"] or "system", "Action": e["action"],
             "Ticket": e["resource"].split(":")[-1], "Edited": e["details"].get("edited", "")}
            for e in a["entries"] if e["action"].startswith("ticket.")]
    st.dataframe(rows, hide_index=True, width="stretch")
