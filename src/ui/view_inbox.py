"""Tickets: list, review drafts with sources, approve / edit / reject / reply, claim, reassign."""
from __future__ import annotations

import streamlit as st

import api

STATUSES = ["Pending review", "Manual reply needed", "Rejected", "Approved", "Sent", "New", "Closed", "(all)"]


def _source_line(f: dict) -> str:
    s = f.get("source", {})
    if s.get("type") == "procedure" and s.get("link"):
        return f"**{f['id']}** {f['text']}  \n↳ [{s['doc_code']} v{s.get('version')} s{s.get('section')} {s.get('section_title', '')}, p.{s.get('page')}]({s['link']})"
    if s.get("type") == "evidence":
        return f"**{f['id']}** {f['text']}  \n↳ evidence: {', '.join(s.get('refs', [])[:4])}"
    if s.get("type") == "calculation":
        return f"**{f['id']}** {f['text']}  \n↳ calculated by the system ({s.get('rules')})"
    return f"**{f['id']}** {f['text']}  \n↳ {s.get('ref') or s.get('doc_code') or s.get('type')}"


def ticket_list() -> int | None:
    c1, c2, c3 = st.columns([2, 1, 1])
    default = st.session_state.get("inbox_status", "Pending review")
    status = c1.selectbox("Status", STATUSES, index=STATUSES.index(default) if default in STATUSES else 0)
    st.session_state.inbox_status = status
    overdue = c2.toggle("Overdue only", disabled=not api.can("tickets:overdue"))
    c3.button("Refresh", width="stretch")
    params = {} if status == "(all)" else {"status": status}
    if overdue:
        params["overdue_only"] = "true"
    rows = api.get("/api/tickets", **params)
    if not rows:
        st.info("No tickets in this view.")
        return None
    table = [{"Ticket": f"#{r['id']}", "Status": r["status"], "Overdue": "⚠️" if r["overdue"] else "",
              "Intent": r["intent"] or "", "Shipment": r["job_no"] or "", "Linked chat": "yes" if r["linked"] else "NO",
              "Assigned": r["assigned_to"] or "-", "Message (masked)": r["preview"]} for r in rows]
    st.dataframe(table, hide_index=True, width="stretch")
    ids = [r["id"] for r in rows]
    qp = st.query_params.get("ticket")
    pre = int(qp) if qp and qp.isdigit() else None
    if pre and pre not in ids:
        ids = [pre] + ids
    return st.selectbox("Open ticket", ids, index=ids.index(pre) if pre in ids else 0, format_func=lambda i: f"#{i}")


def detail(tid: int) -> None:
    try:
        t = api.get(f"/api/tickets/{tid}")
    except api.ApiError as e:
        st.error(e.detail)
        return
    purpose = f"ticket_review:{tid}"
    st.subheader(f"Ticket #{tid} - {t['status']}")
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Shipment", t["job_no"] or "-")
    m2.metric("Chat linked", "yes" if t["linked"] else "NO")
    m3.metric("Intent", (t["intent"] or "-").split(",")[0])
    m4.metric("Overdue", "yes" if t["overdue"] else "no")
    if t["injection_flag"]:
        st.warning("This message tried to give the system instructions. It was not followed.")
    if not t["linked"]:
        st.warning("Sender is NOT linked to a customer: do not share any shipment details (POL-02 s1).")

    show_masked = st.toggle("Show masked text (as the AI saw it)", value=False)
    st.markdown("**Customer message**")
    st.info(t["customer_text_masked"] if show_masked else api.reveal(t["customer_text_masked"], purpose))

    if t["manual_reason"]:
        st.error(f"Manual reply needed: {t['manual_reason']}")

    left, right = st.columns([3, 2])
    with left:
        if t["status"] == "Pending review" and t["draft_text"]:
            meta = t.get("draft_meta") or {}
            st.markdown(f"**Drafted reply** · {meta.get('kind', meta.get('template', ''))}"
                        + (f" · {meta.get('model')} / {meta.get('prompt_version')}" if meta.get("model") else ""))
            shown = api.reveal(t["draft_text"], purpose)
            edited = st.text_area("Edit before approving (optional)", value=shown, height=220, key=f"edit_{tid}")
            b1, b2 = st.columns(2)
            if b1.button("✅ Approve and send", type="primary", key=f"ap_{tid}", width="stretch"):
                body = {"version": t["version"]}
                if edited.strip() != shown.strip():
                    body["text"] = edited
                _act(f"/api/tickets/{tid}/approve", body, "Approved - it will be sent by the worker.")
            with b2.popover("❌ Reject", width="stretch"):
                reason = st.text_input("Reason", key=f"rr_{tid}")
                if st.button("Confirm reject", key=f"rj_{tid}"):
                    _act(f"/api/tickets/{tid}/reject", {"version": t["version"], "reason": reason}, "Rejected.")
        if t["status"] in ("Manual reply needed", "Rejected"):
            st.markdown("**Write the reply yourself** (sending it counts as your approval)")
            txt = st.text_area("Reply", height=180, key=f"reply_{tid}")
            if st.button("Send reply", type="primary", key=f"send_{tid}"):
                _act(f"/api/tickets/{tid}/reply", {"version": t["version"], "text": txt}, "Reply approved - it will be sent.")
        if t["final_text"]:
            st.markdown("**Approved reply**")
            st.success(api.reveal(t["final_text"], purpose))
            if t["edited"] and t["edit_diff"]:
                with st.expander("What the reviewer changed"):
                    st.code(api.reveal(t["edit_diff"], purpose), language="diff")
        c1, c2 = st.columns(2)
        if t["assigned_to"] is None and api.can("tickets:approve") and c1.button("Claim this ticket", key=f"cl_{tid}"):
            _act(f"/api/tickets/{tid}/claim", None, "Assigned to you.")
        if api.can("tickets:reassign"):
            with c2.popover("Reassign"):
                people = api.get("/api/tickets/handlers")
                who = st.selectbox("To", people, format_func=lambda p: f"{p['display_name']} ({p['role']})", key=f"who_{tid}")
                if st.button("Confirm", key=f"ra_{tid}"):
                    _act(f"/api/tickets/{tid}/assign", {"version": t["version"], "user_id": who["id"]}, "Reassigned.")
    with right:
        if t.get("draft_sources"):
            st.markdown("**Sources for the draft** (check facts before approving)")
            for f in t["draft_sources"]:
                st.markdown(api.reveal(_source_line(f), purpose))
        ctx = t.get("context") or {}
        if ctx.get("analysis_flags"):
            with st.expander("Analysis flags"):
                for fl in ctx["analysis_flags"]:
                    st.write("•", fl)
        if ctx.get("similar_cases"):
            with st.expander("Similar closed cases (history - not rules, not evidence)"):
                for c in ctx["similar_cases"]:
                    warn = " ⚠️ " + " ".join(c["warnings"]) if c["warnings"] else ""
                    st.markdown(f"- [{c['case_id']}]({c['link']}){warn}")
        pages = st.session_state.get("_pages", {})
        if t["job_no"] and "shipments" in pages and st.button("Open shipment analysis", key=f"sh_{tid}"):
            st.session_state.shipment_ref = t["job_no"]
            st.switch_page(pages["shipments"])
        with st.expander("History"):
            for e in t["events"]:
                st.write(f"{e['ts'][:16].replace('T', ' ')} · {e['event']} · {e['from'] or ''} → {e['to'] or ''}"
                         + (f" · by user {e['actor_id']}" if e["actor_id"] else " · system"))


def _act(path: str, body: dict | None, ok: str) -> None:
    try:
        api.post(path, json=body)
        st.success(ok)
        st.rerun()
    except api.ApiError as e:
        st.error(f"{e.detail}")


def render() -> None:
    st.title("Tickets")
    tid = ticket_list()
    if tid:
        st.divider()
        detail(tid)
