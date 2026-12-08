"""RAG vs keyword search on our own question set (eval/rag_questions.json).

Methods: semantic (bge-m3, local), BM25 keyword, hybrid (reciprocal-rank fusion).
Each method's "no match" threshold is chosen on the DEV split only; TEST is scored once.
Metrics (test): Hit@1, Hit@3, MRR for the procedure answer on in-scope questions;
abstention accuracy on out-of-scope questions; wrongful abstentions on in-scope ones;
relevant-case precision@3 (expected phrase in the case's 'Cause found' section).
Usage: PYTHONPATH=src python -m app.rag.compare -> logs/rag_comparison.json + docs/rag_comparison.md
"""
from __future__ import annotations

import json
import logging

from app.config import PROJECT_ROOT
from app.db import SessionLocal
from app.privacy.dictionary import build_masker
from app.rag.embed import embed
from app.rag.index import collection
from app.rag.search import _bm25, _chunks_by_id, answerable

K = 10


def ranked(method: str, q: str, masker, cache: dict) -> dict:
    """Return {'procs': [(doc,section,score)...], 'cases': [(case_id,score)...]} without thresholds."""
    key = (method, q)
    if key in cache:
        return cache[key]
    mq = masker.mask(q).text
    chunks = _chunks_by_id()
    if method in ("semantic", "hybrid"):
        vec = embed([mq])[0]
        col = collection()
        pr = col.query(query_embeddings=[vec], n_results=K * 2, where={"$and": [{"kind": "procedure"}, {"status": "Current"}]})
        sem_p = [(chunks[i].doc_code, chunks[i].section, 1 - d) for i, d in zip(pr["ids"][0], pr["distances"][0])]
        cr = col.query(query_embeddings=[vec], n_results=K * 3, where={"kind": "case"})
        sem_c = [(chunks[i].doc_code, 1 - d) for i, d in zip(cr["ids"][0], cr["distances"][0])]
    if method in ("bm25", "hybrid"):
        idx = _bm25()
        kw_p = [(chunks[i].doc_code, chunks[i].section, s) for i, s in idx["procedure"].search(mq, K * 2)]
        kw_c = [(chunks[i].doc_code, s) for i, s in idx["case"].search(mq, K * 3)]

    def dedupe_p(rows):
        seen, out = set(), []
        for d, s, sc in rows:
            if (d, s) not in seen:
                seen.add((d, s)); out.append((d, s, sc))
        return out[:K]

    def dedupe_c(rows):
        seen, out = set(), []
        for c, sc in rows:
            if c not in seen:
                seen.add(c); out.append((c, sc))
        return out[:K]

    if method == "semantic":
        res = {"procs": dedupe_p(sem_p), "cases": dedupe_c(sem_c)}
    elif method == "bm25":
        res = {"procs": dedupe_p(kw_p), "cases": dedupe_c(kw_c)}
    else:  # reciprocal-rank fusion; score for abstention = semantic top score
        def rrf(a, b, keyf):
            sc = {}
            for lst in (a, b):
                for r, row in enumerate(lst):
                    sc[keyf(row)] = sc.get(keyf(row), 0) + 1 / (60 + r)
            return sorted(sc, key=lambda k: -sc[k])
        top = sem_p[0][2] if sem_p else 0
        procs = [(d, s, top) for d, s in rrf(dedupe_p(sem_p), dedupe_p(kw_p), lambda r: (r[0], r[1]))][:K]
        topc = sem_c[0][1] if sem_c else 0
        cases = [(c, topc) for c in rrf(dedupe_c(sem_c), dedupe_c(kw_c), lambda r: r[0])][:K]
        res = {"procs": procs, "cases": cases, "sem_top": max(top, topc), "kw_top": kw_p[0][2] if kw_p else 0.0}
    cache[key] = res
    return res


def score_split(method: str, items: list[dict], thr: float, masker, cache: dict) -> dict:
    chunks = _chunks_by_id()
    cause_text = {c.doc_code: c.masked_text.lower() for c in chunks.values() if c.kind == "case" and c.section == "3"}
    inscope = [q for q in items if q["expect"]]
    oos = [q for q in items if not q["expect"]]
    h1 = h3 = rr = wrong_abstain = doc_h1 = 0
    case_hits = case_n = 0
    per_q = []
    def answered(r):
        if isinstance(thr, tuple):
            return answerable(r["sem_top"], r["kw_top"], *thr)
        return bool([p for p in r["procs"] if p[2] >= thr] or [c for c in r["cases"] if c[1] >= thr])

    for q in inscope:
        r = ranked(method, q["q"], masker, cache)
        procs = (r["procs"] if answered(r) else []) if isinstance(thr, tuple) else [p for p in r["procs"] if p[2] >= thr]
        exp = {tuple(e) for e in q["expect"]}
        ranks = [i for i, p in enumerate(procs) if (p[0], p[1]) in exp]
        doc_h1 += bool(procs) and procs[0][0] in {e[0] for e in exp}
        if not procs:
            wrong_abstain += 1
        if ranks:
            h1 += ranks[0] == 0; h3 += ranks[0] < 3; rr += 1 / (ranks[0] + 1)
        if q.get("case_kw"):
            top_cases = ([c for c, _ in r["cases"]] if answered(r) else [])[:3] if isinstance(thr, tuple) else [c for c, s in r["cases"] if s >= thr][:3]
            case_n += 3
            case_hits += sum(q["case_kw"].lower() in cause_text.get(c, "") for c in top_cases)
        per_q.append({"q": q["q"], "top3": [f"{d} s{s}" for d, s, _ in procs[:3]], "hit_rank": ranks[0] + 1 if ranks else None})
    abstain_ok = 0
    for q in oos:
        r = ranked(method, q["q"], masker, cache)
        ok = not answered(r)
        abstain_ok += ok
        per_q.append({"q": q["q"], "out_of_scope": True, "abstained": ok})
    n = max(1, len(inscope))
    return {"in_scope": len(inscope), "out_of_scope": len(oos), "doc_hit@1": round(doc_h1 / n, 3), "hit@1": round(h1 / n, 3), "hit@3": round(h3 / n, 3),
            "mrr": round(rr / n, 3), "wrong_abstentions": wrong_abstain,
            "abstention_accuracy": round(abstain_ok / max(1, len(oos)), 3),
            "case_precision@3": round(case_hits / case_n, 3) if case_n else None, "per_question": per_q}


def choose_threshold(method: str, dev: list[dict], masker, cache: dict) -> float:
    """Midpoint between the highest top score of an out-of-scope dev question and the
    lowest top score of an in-scope dev question (max-margin cut). Dev split only."""
    def top(q):
        r = ranked(method, q["q"], masker, cache)
        s = [p[2] for p in r["procs"][:1]] + [c[1] for c in r["cases"][:1]]
        return max(s) if s else 0.0
    oos = [top(q) for q in dev if not q["expect"]]
    ins = [top(q) for q in dev if q["expect"]]
    hi_oos, lo_ins = max(oos, default=0.0), min(ins, default=1.0)
    if hi_oos < lo_ins:
        return round((hi_oos + lo_ins) / 2, 4)
    return round(hi_oos + 1e-4, 4)  # overlap: refuse everything that looks like out-of-scope


def choose_gate(dev: list[dict], masker, cache: dict) -> tuple[float, float, float]:
    """Hybrid gate from dev: t_high above every out-of-scope semantic score (+0.05 margin),
    t_low just under every in-scope semantic score (-0.05), b_min = BM25 max-margin cut."""
    rows = [(bool(q["expect"]), ranked("hybrid", q["q"], masker, cache)) for q in dev]
    sem_in = [r["sem_top"] for i, r in rows if i]; sem_out = [r["sem_top"] for i, r in rows if not i]
    kw_in = [r["kw_top"] for i, r in rows if i]; kw_out = [r["kw_top"] for i, r in rows if not i]
    t_high = round(max(max(sem_out) + 0.05, (max(sem_out) + min(sem_in)) / 2), 3)
    t_low = round(min(sem_in) - 0.05, 3)
    b_min = round((max(kw_out) + min(kw_in)) / 2, 2)
    return t_high, t_low, b_min


def run() -> dict:
    logging.disable(logging.INFO)
    qs = json.loads((PROJECT_ROOT / "eval" / "rag_questions.json").read_text(encoding="utf-8"))
    with SessionLocal() as db:
        masker = build_masker(db)
    cache: dict = {}
    out = {}
    for m in ("semantic", "bm25", "hybrid"):
        thr = choose_gate(qs["dev"], masker, cache) if m == "hybrid" else choose_threshold(m, qs["dev"], masker, cache)
        res = score_split(m, qs["test"], thr, masker, cache)
        out[m] = {"threshold_from_dev": thr, **res}
    (PROJECT_ROOT / "logs" / "rag_comparison.json").write_text(json.dumps(out, indent=2))
    def gate_txt(t):
        return f"sem>={t[0]} or (sem>={t[1]} and BM25>={t[2]})" if isinstance(t, (list, tuple)) else str(t)

    rows = ["| Method | No-match threshold (dev) | Document Hit@1 | Section Hit@1 | Section Hit@3 | MRR | Wrong abstentions | Out-of-scope correctly refused | Relevant cases P@3 |",
            "|---|---|---|---|---|---|---|---|---|"]
    for m, r in out.items():
        rows.append(f"| {m} | {gate_txt(r['threshold_from_dev'])} | {r['doc_hit@1']} | {r['hit@1']} | {r['hit@3']} | {r['mrr']} | "
                    f"{r['wrong_abstentions']}/{r['in_scope']} | {r['abstention_accuracy']} | {r['case_precision@3']} |")
    md = ("# RAG vs keyword search\n\nOwn question set `eval/rag_questions.json`: test split = "
          f"{out['semantic']['in_scope']} in-scope (English, Malay, paraphrased) + {out['semantic']['out_of_scope']} out-of-scope. "
          "Thresholds chosen on the separate dev split only. Current procedures only.\n\n" + "\n".join(rows) + "\n")
    (PROJECT_ROOT / "docs" / "rag_comparison.md").write_text(md, encoding="utf-8")
    return out


if __name__ == "__main__":
    r = run()
    for m, v in r.items():
        print(m, {k: v[k] for k in v if k != "per_question"})
