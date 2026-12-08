"""Retrieval over the masked knowledge base, with page-level citations.

- Only CURRENT procedures are searchable (status filter inside the vector query).
- Closed cases are returned separately, labelled as history (never rules); incomplete
  and bad-practice cases carry a warning.
- Below RAG_MIN_SCORE the answer is "no matching procedure or case".
- `keyword_search` is a plain BM25 baseline over the same masked chunks.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from functools import lru_cache
from urllib.parse import quote

from sqlalchemy import select

from app import models as M
from app.config import get_settings
from app.db import SessionLocal
from app.privacy.masker import Masker
from app.rag.embed import EmbeddingError, embed
from app.rag.index import collection

CASE_NOTE = "Closed case - shows how a similar problem was handled before. Not a rule and not evidence for the current shipment."
QUALITY_WARN = {"incomplete": "Incomplete record (outcome or action not recorded) - do not rely on it.",
                "bad_practice": "Recorded as BAD PRACTICE by a supervisor - do not repeat."}
NO_MATCH = "No matching procedure or case."


def link(kind: str, file: str, page: int) -> str:
    folder = "procedures" if kind == "procedure" else "closed_cases"
    return f"{get_settings().public_base_url}/files/{folder}/{quote(file)}#page={page}"


def _cite(meta: dict, doc: str, score: float, chunk: M.KbChunk | None) -> dict:
    return {"doc_code": meta["doc_code"], "version": meta.get("version") or None,
            "title": chunk.title if chunk else None, "section": meta["section"],
            "section_title": chunk.section_title if chunk else None, "page": int(meta["page"]),
            "status": meta["status"], "score": round(score, 4), "link": link(meta["kind"], meta["file"], int(meta["page"])),
            "text": doc}


@lru_cache(maxsize=1)
def _chunks_by_id() -> dict[str, M.KbChunk]:
    with SessionLocal() as db:
        return {c.id: c for c in db.scalars(select(M.KbChunk))}


def semantic_search(query: str, masker: Masker, k_proc: int = 3, k_case: int = 3,
                    min_score: float | None = None, direction: str | None = None) -> dict:
    s = get_settings()
    min_score = s.rag_min_score if min_score is None else min_score
    q = masker.mask(query).text            # customer text may contain names/phones
    vec = embed([q])[0]
    col = collection()
    chunks = _chunks_by_id()
    pr = col.query(query_embeddings=[vec], n_results=k_proc * 3,
                   where={"$and": [{"kind": "procedure"}, {"status": "Current"}]})
    procs, seen = [], set()
    for cid, doc, meta, dist in zip(pr["ids"][0], pr["documents"][0], pr["metadatas"][0], pr["distances"][0]):
        score = 1 - dist
        if score < min_score or (meta["doc_code"], meta["section"]) in seen:
            continue
        seen.add((meta["doc_code"], meta["section"]))
        procs.append(_cite(meta, doc, score, chunks.get(cid)))
        if len(procs) == k_proc:
            break
    where = {"kind": "case"} if not direction else {"$and": [{"kind": "case"}, {"direction": direction}]}
    cr = col.query(query_embeddings=[vec], n_results=k_case * 6, where=where)
    by_case: dict[str, dict] = {}
    for cid, doc, meta, dist in zip(cr["ids"][0], cr["documents"][0], cr["metadatas"][0], cr["distances"][0]):
        score = 1 - dist
        if score < min_score:
            continue
        c = by_case.setdefault(meta["doc_code"], {"case_id": meta["doc_code"], "score": round(score, 4),
                                                  "quality": meta["quality"], "note": CASE_NOTE,
                                                  "warnings": [QUALITY_WARN[q] for q in meta["quality"].split(",") if q in QUALITY_WARN],
                                                  "sections": []})
        c["sections"].append(_cite(meta, doc, score, chunks.get(cid)))
    cases = sorted(by_case.values(), key=lambda c: -c["score"])[:k_case]
    no_match = not procs and not cases
    return {"query_masked": q, "procedures": procs, "cases": cases, "no_match": no_match,
            "message": NO_MATCH if no_match else None, "method": f"semantic ({s.embedding_model}, local)"}


def answerable(sem: float, kw: float, t_high: float, t_low: float, b_min: float) -> bool:
    """Two-signal gate: strong meaning match, or a moderate one that keyword search agrees with."""
    return sem >= t_high or (sem >= t_low and kw >= b_min)


def search_kb(query: str, masker: Masker, k_proc: int = 3, k_case: int = 3,
              min_score: float | None = None, direction: str | None = None) -> dict:
    """Production retriever: hybrid = semantic + BM25 fused by reciprocal rank (best on the
    held-out comparison, see docs/rag_comparison.md). Whether to answer at all is decided by
    the semantic score (no match below RAG_MIN_SCORE); fused order decides the ranking."""
    s = get_settings()
    import hashlib
    from app.infra.kv import cache_get, cache_set, cache_version
    ck = "kb:" + cache_version("kb") + ":" + hashlib.sha256(
        f"{masker.mask(query).text}|{k_proc}|{k_case}|{direction}|{min_score}".encode()).hexdigest()
    if (hit := cache_get(ck)) is not None:
        return {**hit, "cached": True}
    res = _search_kb(query, masker, k_proc, k_case, min_score, direction, s)
    cache_set(ck, res)
    return res


def _search_kb(query, masker, k_proc, k_case, min_score, direction, s) -> dict:
    try:
        sem = semantic_search(query, masker, k_proc=10, k_case=10, min_score=0.0, direction=direction)
    except EmbeddingError:
        return _keyword_only(query, masker, k_proc, k_case, s)
    kw = keyword_search(query, masker, k_proc=10, k_case=10)
    top_sem = max([p["score"] for p in sem["procedures"][:1]] + [c["score"] for c in sem["cases"][:1]] + [0.0])
    top_kw = max([p["score"] for p in kw["procedures"][:1]] + [0.0])
    if not answerable(top_sem, top_kw, s.rag_min_score if min_score is None else min_score,
                      s.rag_low_score, s.rag_bm25_min):
        return {"query_masked": sem["query_masked"], "procedures": [], "cases": [], "no_match": True,
                "message": NO_MATCH, "method": "hybrid", "top_score": round(top_sem, 4)}
    min_score = s.rag_low_score  # once answerable, keep results that are at least moderately similar
    chunks = _chunks_by_id()

    def rrf(lists):
        sc: dict = {}
        for lst in lists:
            for r, key in enumerate(lst):
                sc[key] = sc.get(key, 0) + 1 / (60 + r)
        return sorted(sc, key=lambda k: -sc[k])

    sem_p = {(p["doc_code"], p["section"]): p for p in sem["procedures"]}
    order = rrf([list(sem_p), [(p["doc_code"], p["section"]) for p in kw["procedures"]]])
    by_key = {(c.doc_code, c.section): c for c in chunks.values() if c.kind == "procedure" and c.status == "Current"}
    procs = []
    for key in order:
        if key in sem_p and sem_p[key]["score"] < min_score * 0.85:
            continue  # weakly related section: keep the answer focused
        c = by_key.get(key)
        if c:
            procs.append(sem_p.get(key) or {"doc_code": c.doc_code, "version": c.version, "title": c.title,
                                            "section": c.section, "section_title": c.section_title, "page": c.page,
                                            "status": c.status, "score": None, "link": link("procedure", c.file, c.page),
                                            "text": c.masked_text})
        if len(procs) == k_proc:
            break
    sem_c = {c["case_id"]: c for c in sem["cases"]}
    case_order = rrf([list(sem_c), [c["case_id"] for c in kw["cases"]]])
    cases = [sem_c[c] for c in case_order if c in sem_c and sem_c[c]["score"] >= min_score][:k_case]
    return {"query_masked": sem["query_masked"], "procedures": procs, "cases": cases, "no_match": not procs and not cases,
            "message": None if (procs or cases) else NO_MATCH, "method": "hybrid", "top_score": round(top_sem, 4)}


def _keyword_only(query, masker, k_proc, k_case, s) -> dict:
    """Degraded mode (embedding model down): BM25 only, with its own dev-derived threshold.
    Weaker on Malay and paraphrases (see docs/rag_comparison.md) - flagged as degraded."""
    kw = keyword_search(query, masker, k_proc=k_proc, k_case=k_case)
    chunks = _chunks_by_id()
    procs = [p for p in kw["procedures"] if p["score"] >= s.rag_bm25_only_min]
    for p in procs:
        c = next((c for c in chunks.values() if c.doc_code == p["doc_code"] and c.section == p["section"]
                  and c.status == "Current"), None)
        if c:
            p.update(title=c.title, section_title=c.section_title, status=c.status, text=c.masked_text)
    no = not procs
    return {"query_masked": kw["query_masked"], "procedures": procs, "cases": [], "no_match": no,
            "message": NO_MATCH if no else None, "method": "bm25 (degraded: embedding service unavailable)",
            "degraded": True, "top_score": None}


# --- BM25 keyword baseline ---------------------------------------------------------
TOKEN_RE = re.compile(r"[a-z0-9]+")
STOP = set("a an the of to and or for in on at is are be by with from this that it as was were do does did can "
           "my our your we you i what why how which when who".split())


def _tok(s: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(s.lower()) if t not in STOP and len(t) > 1]


class BM25:
    def __init__(self, docs: list[tuple[str, str]], k1: float = 1.5, b: float = 0.75):
        self.ids = [i for i, _ in docs]
        self.toks = [_tok(t) for _, t in docs]
        self.k1, self.b = k1, b
        self.avg = sum(map(len, self.toks)) / max(1, len(self.toks))
        df = Counter(t for d in self.toks for t in set(d))
        n = len(self.toks)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tf = [Counter(d) for d in self.toks]

    def search(self, query: str, k: int = 10) -> list[tuple[str, float]]:
        q = _tok(query)
        scores = []
        for i, (tf, d) in enumerate(zip(self.tf, self.toks)):
            s = 0.0
            for t in q:
                if t in tf:
                    s += self.idf[t] * tf[t] * (self.k1 + 1) / (tf[t] + self.k1 * (1 - self.b + self.b * len(d) / self.avg))
            if s > 0:
                scores.append((self.ids[i], s))
        return sorted(scores, key=lambda x: -x[1])[:k]


@lru_cache(maxsize=1)
def _bm25() -> dict[str, BM25]:
    chunks = _chunks_by_id().values()
    return {"procedure": BM25([(c.id, c.masked_text) for c in chunks if c.kind == "procedure" and c.status == "Current"]),
            "case": BM25([(c.id, c.masked_text) for c in chunks if c.kind == "case"])}


def keyword_search(query: str, masker: Masker, k_proc: int = 3, k_case: int = 3) -> dict:
    q = masker.mask(query).text
    chunks = _chunks_by_id()
    idx = _bm25()
    procs, seen = [], set()
    for cid, sc in idx["procedure"].search(q, k_proc * 3):
        c = chunks[cid]
        if (c.doc_code, c.section) in seen:
            continue
        seen.add((c.doc_code, c.section))
        procs.append({"doc_code": c.doc_code, "version": c.version, "section": c.section, "page": c.page,
                      "score": round(sc, 3), "link": link("procedure", c.file, c.page)})
        if len(procs) == k_proc:
            break
    cases = []
    for cid, sc in idx["case"].search(q, k_case * 6):
        c = chunks[cid]
        if c.doc_code not in [x["case_id"] for x in cases]:
            cases.append({"case_id": c.doc_code, "score": round(sc, 3), "quality": c.quality})
        if len(cases) == k_case:
            break
    return {"query_masked": q, "procedures": procs, "cases": cases, "no_match": not procs and not cases,
            "method": "BM25 keyword"}
