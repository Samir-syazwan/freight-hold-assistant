"""Build the knowledge-base index: chunk -> mask -> embed (local) -> ChromaDB + kb_chunks.

Usage: PYTHONPATH=src python -m app.rag.index
Personal data is masked BEFORE embedding and indexing; the vector store only ever
holds masked text. Superseded procedures are indexed with status=Superseded and
filtered out at query time (kept so the filter can be shown and tested).
"""
from __future__ import annotations

import logging
import threading
import time

import chromadb
from sqlalchemy import insert, text

from app import models as M
from app.config import get_settings
from app.db import SessionLocal, init_db
from app.privacy.dictionary import build_masker
from app.rag.chunk import case_chunks, procedure_chunks
from app.rag.embed import embed
from app.rag.register import procedure_rows

log = logging.getLogger("rag.index")
COLLECTION = "knowledge_base"


_client = None
_lock = threading.Lock()


def _chroma():
    """One shared client per process: creating clients concurrently races inside Chroma
    (found by the load test)."""
    global _client
    with _lock:
        if _client is None:
            s = get_settings()
            s.chroma_dir.mkdir(parents=True, exist_ok=True)
            _client = chromadb.PersistentClient(path=str(s.chroma_dir), settings=chromadb.Settings(anonymized_telemetry=False))
        return _client


def collection(reset: bool = False):
    client = _chroma()
    if reset:
        try:
            client.delete_collection(COLLECTION)
        except Exception:
            pass
    return client.get_or_create_collection(COLLECTION, metadata={"hnsw:space": "cosine"})


def build() -> dict:
    init_db()
    s = get_settings()
    t0 = time.time()
    with SessionLocal() as db:
        chunks = procedure_chunks(procedure_rows(db)) + case_chunks(s.company_files_dir / "closed_cases")
        db.commit()
        masker = build_masker(db)
        masked = [masker.mask(c.text).text for c in chunks]
        masker.vault.flush(db)
        db.commit()
    vectors = embed(masked)
    col = collection(reset=True)
    metas = [{"kind": c.kind, "doc_code": c.doc_code, "status": c.status, "version": c.version or "",
              "section": c.section, "page": c.page, "file": c.file, "quality": c.meta.get("quality", "ok"),
              "direction": c.meta.get("direction", "")} for c in chunks]
    for i in range(0, len(chunks), 256):
        col.add(ids=[c.id for c in chunks[i:i + 256]], embeddings=vectors[i:i + 256],
                documents=masked[i:i + 256], metadatas=metas[i:i + 256])
    with SessionLocal.begin() as db:
        db.execute(text("TRUNCATE kb_chunks"))
        db.execute(insert(M.KbChunk), [{
            "id": c.id, "kind": c.kind, "doc_code": c.doc_code, "title": c.title, "version": c.version,
            "status": c.status, "file": c.file, "section": c.section, "section_title": c.section_title,
            "page": c.page, "quality": c.meta.get("quality", "ok"), "meta": c.meta, "masked_text": m}
            for c, m in zip(chunks, masked)])
    from app.infra.kv import cache_bump
    cache_bump('kb')
    return {"chunks": len(chunks), "procedure_chunks": sum(c.kind == "procedure" for c in chunks),
            "case_chunks": sum(c.kind == "case" for c in chunks), "dims": len(vectors[0]) if vectors else 0,
            "seconds": round(time.time() - t0, 1), "model": s.embedding_model}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print(build())
