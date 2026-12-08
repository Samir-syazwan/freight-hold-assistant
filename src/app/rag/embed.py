"""Embedding client. Default: local Ollama (bge-m3) - text never leaves the machine.
Callers must pass masked text only (index.py and search.py do)."""
from __future__ import annotations

import httpx

from app.config import get_settings


class EmbeddingError(RuntimeError):
    pass


def embed(texts: list[str], batch: int = 32, timeout: float = 30.0) -> list[list[float]]:
    """Embeds texts; small batches (queries) are cached by text hash - index builds are not."""
    if len(texts) <= 4:
        import hashlib
        from app.infra.kv import cache_get, cache_set
        keys = [f"emb:{get_settings().embedding_model}:{hashlib.sha256(t.encode()).hexdigest()}" for t in texts]
        hits = [cache_get(k) for k in keys]
        miss = [i for i, h in enumerate(hits) if h is None]
        if miss:
            fresh = _embed([texts[i] for i in miss], batch, timeout)
            for i, v in zip(miss, fresh):
                hits[i] = v
                cache_set(keys[i], v, ttl=86400)
        return hits
    return _embed(texts, batch, timeout)


def _embed(texts: list[str], batch: int = 32, timeout: float = 120.0) -> list[list[float]]:
    s = get_settings()
    if s.embedding_provider != "ollama":
        raise EmbeddingError(f"Unsupported EMBEDDING_PROVIDER {s.embedding_provider!r}")
    import time
    from app.infra.kv import breaker_failure, breaker_open
    if breaker_open("embed"):
        raise EmbeddingError("embedding service circuit open")   # fail fast while it is down
    out: list[list[float]] = []
    with httpx.Client(base_url=s.ollama_base_url, timeout=timeout) as client:
        for i in range(0, len(texts), batch):
            part = texts[i:i + batch]
            for attempt in range(3):
                try:
                    r = client.post("/api/embed", json={"model": s.embedding_model, "input": part})
                    r.raise_for_status()
                    out.extend(r.json()["embeddings"])
                    break
                except (httpx.HTTPError, KeyError) as exc:
                    if attempt == 2:
                        breaker_failure("embed")
                        raise EmbeddingError(f"embedding failed: {type(exc).__name__}") from exc
                    time.sleep(0.5 * 2 ** attempt)   # backoff 0.5 s, 1 s
    return out
