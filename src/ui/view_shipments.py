"""Shipment lookup: cause, evidence, timeline, D&D split and documents."""
from __future__ import annotations

import streamlit as st

import api

FLAG_HELP = {
    "NOT_ENOUGH_EVIDENCE": "No recorded cause - answer manually.",
    "UNATTRIBUTED_DAYS": "Some chargeable days are not explained by any recorded hold.",
    "OVERLAPPING_CAUSES": "Causes overlap; POL-01 has no rule - supervisor decides the split.",
    "INFERRED_PERIOD": "A hold period was inferred from release/gate dates.",
    "CONFLICTING_REFERENCES": "Some emails reference another job too and were not used.",
    "BILLING_DISCREPANCY": "A billed D&D line does not match the tariff calculation.",
    "STORAGE_UNVERIFIED": "Port storage was billed but the loading date is not in the evidence.",
}


def render() -> None:
    st.title("Shipments")
    ref = st.text_input("Job, B/L or container number", value=st.session_state.get("shipment_ref", ""),
                        placeholder="e.g. IM260097, PLCN26188348 or KMRU 143608 9")
    if not ref:
        return
    st.session_state.shipment_ref = ref
    try:
        a = api.get(f"/api/shipments/{ref.strip()}/analysis")
    except api.ApiError as e:
        st.error(e.detail)
        return
    if a.get("ambiguous"):
        st.warning(f"This reference matches several shipments: {', '.join(a['candidates'])}. Please use the job number.")
        return
    purpose = f"shipment_view:{a['job_no']}"
    reveal = st.toggle("Show real names in evidence (logged)", value=False)
    R = (lambda s: api.reveal(s, purpose)) if reveal else (lambda s: s)

    st.subheader(f"{a['job_no']} · {a['direction'].title()} · status {a['status']}")
    c = st.columns(4)
    c[0].metric("B/L", a["bl_no"] or "-")
    c[1].metric("Carrier", a["carrier"] or "-")
    c[2].metric("Vessel", a["vessel"] or "-")
    c[3].metric("ETA" if a["direction"] == "IMPORT" else "ETD", a["eta_etd"] or "-")

    pc = a["primary_cause"]
    if pc:
        st.success(f"**Most likely cause:** {pc['label']}  \n**Who pays (procedure):** {pc['payer']} · _{pc['procedure']}_")
    for f in a["flags"]:
        code = f.split(":")[0]
        (st.error if code in ("NOT_ENOUGH_EVIDENCE", "BILLING_DISCREPANCY") else st.warning)(f"{code}: {FLAG_HELP.get(code, f)}")

    tab_h, tab_t, tab_d, tab_docs = st.tabs(["Holds & evidence", "Timeline", "D&D", "Documents"])
    with tab_h:
        if not a["holds"]:
            st.info("No hold recorded.")
        for h in a["holds"]:
            period = f"{h['start']} → {h['end'] or 'now'}" + (" (open)" if h["open"] else "") if h["start"] else "undated"
            with st.expander(f"{h['label']} · {period} · {h['days']} day(s) · evidence {h['strength']}", expanded=h["cause"] == (pc or {}).get("code")):
                st.caption(f"Payer: {h['payer']} · {h['procedure']}")
                for e in h["evidence"]:
                    st.markdown(f"- **{e['source']}** `{e['ref']}` {e['date'] or ''}  \n  {R(e['snippet'])}")
        if a["conflicting_evidence"]:
            with st.expander("Conflicting references (not used as evidence)"):
                for e in a["conflicting_evidence"]:
                    st.write(f"{e['ref']}: {R(e['snippet'])}")
    with tab_t:
        st.dataframe([{"Date": e["date"], "Event": e["event"], "Source": e["source"], "Reference": e["ref"]} for e in a["timeline"]],
                     hide_index=True, width="stretch")
    with tab_d:
        d = a["dd"]
        c = st.columns(4)
        c[0].metric("Free days", d["free_days"] if d["free_days"] is not None else "-")
        c[1].metric("Chargeable days", d["chargeable_days"])
        c[2].metric("Total (RM)", d["total"])
        c[3].metric("Still accruing", "yes" if d["accruing"] else "no")
        st.markdown("**Per container** (calculated in code, TAR-01 v3)")
        st.dataframe([{"Container": x["container_no"], "Size": x["size_ft"], "Start": x["start"], "End": x["end"],
                       "Free time ends": x["free_time_ends"], "Days used": x["days_used"], "Chargeable": x["chargeable_days"],
                       "RM": x["amount"]} for x in d["containers"]], hide_index=True, width="stretch")
        if d["by_cause"]:
            st.markdown("**Split by cause and party** (POL-01 s2.2-2.3)")
            st.dataframe([{"Cause": r["label"], "Hold period": r["hold_period"], "Days caused": r["days_caused"], "RM": r["amount"],
                           "Payer": r["payer"], "Procedure": r["procedure"]} for r in d["by_cause"]], hide_index=True, width="stretch")
        if d["unattributed"] and d["unattributed"]["days"]:
            st.warning(f"{d['unattributed']['days']} day(s) / RM {d['unattributed']['amount']} not explained by any recorded hold.")
        if d["billed"]:
            st.markdown("**Billed lines vs calculation**")
            st.dataframe(d["billed"], hide_index=True, width="stretch")
        if d["storage"]:
            st.markdown("**Port storage (rolled / late export boxes, TAR-01 s4.1)**")
            st.dataframe(d["storage"], hide_index=True, width="stretch")
        if d["credit_notes"]:
            st.caption("Credit notes: " + ", ".join(f"{c['description']} RM {c['amount']}" for c in d["credit_notes"]))
    with tab_docs:
        try:
            docs = api.get(f"/api/shipments/{a['job_no']}/documents")
        except api.ApiError as e:
            st.error(e.detail)
            return
        mm = docs["mismatches"]
        if mm:
            st.markdown("**Document mismatches**")
            st.dataframe([{"Check": m["check"], "Verdict": m["verdict"], "A": f"{m['field_a']}={R(m['value_a'] or '')}",
                           "B": f"{m['field_b']}={R(m['value_b'] or '')}"} for m in mm], hide_index=True, width="stretch")
            st.caption("ocr_uncertain = possibly a misread on a scanned copy; check the original.")
        for doc in docs["documents"]:
            label = f"{doc['doc_type']} · {doc['file']} p{doc['pages']} · {doc['method']}" + \
                    (f" · OCR {doc['ocr_confidence']:.2f}" if doc["method"] == "ocr" else "") + (" · ID COPY (withheld)" if doc["sensitive"] else "")
            with st.expander(label):
                st.text(R(doc["masked_text"]))
