"""Phase 6 tests: chunking, BM25, answer gate, retrieval rules, file endpoint."""
import pymupdf
import pytest

from app.rag.chunk import _lines, _sections
from app.rag.search import BM25, answerable


def _pdf(tmp_path, pages):
    doc = pymupdf.open()
    for text in pages:
        p = doc.new_page()
        y = 72
        for line in text.split("\n"):
            p.insert_text((72, y), line, fontsize=10)
            y += 14
    path = tmp_path / "t.pdf"
    doc.save(path)
    return path


def test_sections_keep_numbering_and_pages(tmp_path):
    path = _pdf(tmp_path, [
        "Some procedure\nDocument X, version 3.\n1. Purpose\n1.1 Applies to permits.\n2. Actions\n2.1 Check the HS code.",
        "2.2 Tell the customer.\n3. Charges\n3.1 Consignee pays.\nPage 2 of 2",
    ])
    _, secs = _sections(_lines(path))
    assert [s["num"] for s in secs] == ["1", "2", "3"]
    assert secs[1]["pages"] == [1, 2] and secs[2]["pages"] == [2]
    assert any("2.2 Tell the customer." in l for l in secs[1]["lines"])
    assert not any("Page 2 of 2" in l for s in secs for l in s["lines"])  # footer removed


def test_bm25_ranks_keyword_match_first():
    bm = BM25([("a", "customs physical examination charges"), ("b", "vessel delay notice"), ("c", "permit pending")])
    assert bm.search("who pays for customs examination")[0][0] == "a"
    assert bm.search("nasi lemak recipe") == []


def test_answer_gate():
    assert answerable(0.70, 0.0, 0.555, 0.458, 7.14)          # strong meaning match
    assert answerable(0.50, 11.0, 0.555, 0.458, 7.14)         # moderate + keyword agreement
    assert not answerable(0.50, 4.7, 0.555, 0.458, 7.14)      # moderate, no keyword support
    assert not answerable(0.40, 20.0, 0.555, 0.458, 7.14)     # too far in meaning


def _ready():
    try:
        import httpx
        from app.config import get_settings
        from app.rag.index import collection
        httpx.get(get_settings().ollama_base_url + "/api/tags", timeout=2).raise_for_status()
        return collection().count() > 0
    except Exception:
        return False


needs_index = pytest.mark.skipif(not _ready(), reason="local index / Ollama not available")


@needs_index
def test_only_current_procedures_and_citations():
    from app.db import SessionLocal
    from app.privacy.dictionary import build_masker
    from app.rag.search import search_kb
    with SessionLocal() as db:
        m = build_masker(db)
    r = search_kb("Import permit pending - what must ops do and who pays?", m)
    assert r["procedures"] and all(p["status"] == "Current" for p in r["procedures"])
    assert not any(p["doc_code"] == "SOP-IMP-04" and p["version"] == "2" for p in r["procedures"])
    p = r["procedures"][0]
    assert p["link"].endswith(f"#page={p['page']}") and "/files/procedures/" in p["link"]
    for c in r["cases"]:
        assert "Not a rule" in c["note"]
        if "bad_practice" in c["quality"]:
            assert any("BAD PRACTICE" in w for w in c["warnings"])


@needs_index
def test_no_match_for_out_of_scope():
    from app.db import SessionLocal
    from app.privacy.dictionary import build_masker
    from app.rag.search import search_kb
    with SessionLocal() as db:
        m = build_masker(db)
    r = search_kb("Who won the football match last night?", m)
    assert r["no_match"] and r["message"] == "No matching procedure or case."


@needs_index
def test_file_endpoint_whitelist(staff_headers):
    from fastapi.testclient import TestClient
    from app.main import app
    c, hd = TestClient(app), staff_headers("ops_exec")
    assert c.get("/files/procedures/SOP-IMP-04_v3_import_permit.pdf", headers=hd).status_code == 200
    for bad in ("/files/procedures/..%2F..%2F.env", "/files/procedures/PROCEDURE_REGISTER.csv",
                "/files/exports/LEGACY_CHARGES.csv"):
        assert c.get(bad, headers=hd).status_code == 404
