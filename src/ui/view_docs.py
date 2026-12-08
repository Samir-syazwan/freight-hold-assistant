"""Document review: unlinked documents and OCR-uncertain mismatches go to a person, not a guess."""
from __future__ import annotations

import streamlit as st

import api


def render() -> None:
    st.title("Document review")
    st.caption("Documents the system could not link to a job, and mismatches it could not decide from a poor scan. "
               "Text is masked; ID-card copies are withheld.")
    try:
        q = api.get("/api/documents/review")
    except api.ApiError as e:
        st.error(e.detail)
        return
    t1, t2 = st.tabs([f"Unlinked documents ({len(q['unlinked'])})", f"Uncertain mismatches ({len(q['uncertain'])})"])
    with t1:
        if not q["unlinked"]:
            st.success("Every document is linked to a job.")
        for d in q["unlinked"]:
            label = f"#{d['id']} · {d['doc_type']} · {d['file']} p.{d['pages']} · {d['method']} conf {d['ocr_confidence']}"
            with st.expander(("🔒 " if d["sensitive"] else "") + label):
                if d["sensitive"]:
                    st.warning("ID-card copy: text withheld. Handle it under the privacy procedure; do not link it to a reply.")
                    continue
                if d["note"]:
                    st.caption(d["note"])
                st.code(d["masked_text"] or "(no readable text)", language=None)
                c1, c2 = st.columns([3, 1])
                job = c1.text_input("Link to job", key=f"job_{d['id']}", placeholder="IM260001 or EX260001")
                if c2.button("Link", key=f"link_{d['id']}") and job:
                    try:
                        api.post(f"/api/documents/{d['id']}/link", json={"job_no": job.strip().upper()})
                        st.success(f"Linked to {job.strip().upper()}.")
                        st.rerun()
                    except api.ApiError as e:
                        st.error(e.detail)
    with t2:
        if not q["uncertain"]:
            st.success("No uncertain mismatches.")
        for m in q["uncertain"]:
            with st.container(border=True):
                st.markdown(f"**{m['job_no']}** · {m['check']}  \n"
                            f"doc #{m['doc_a']} {m['field_a']} = `{m['value_a']}`  \n"
                            f"doc #{m['doc_b']} {m['field_b']} = `{m['value_b']}`")
                c1, c2, _ = st.columns([1, 1, 3])
                for col, decision, text in ((c1, "confirm", "Real mismatch"), (c2, "dismiss", "Scan error / cosmetic")):
                    if col.button(text, key=f"{decision}_{m['id']}"):
                        try:
                            api.post(f"/api/documents/mismatches/{m['id']}/decide", json={"decision": decision})
                            st.rerun()
                        except api.ApiError as e:
                            st.error(e.detail)
