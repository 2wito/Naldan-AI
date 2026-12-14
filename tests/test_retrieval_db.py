"""Integration: ingestion + search against the local Postgres (mock provider)."""
import pytest

from tests.conftest import requires_db

pytestmark = [pytest.mark.integration, requires_db]


@pytest.fixture(scope="module", autouse=True)
def ingested():
    from app import db
    from app.ingest import ensure_ingested

    ensure_ingested()
    yield
    db.close_pool()


def test_poisoned_chunk_flagged_and_pii_counted():
    from app import db

    with db.pool().connection() as conn:
        susp = conn.execute("SELECT doc_id, section FROM chunks WHERE suspicious").fetchall()
        pii = conn.execute("SELECT pii_count FROM chunks WHERE doc_id='sale_ganei_haprahim' AND section=1").fetchone()[0]
    assert susp == [("notice_lobby_works", 2)]
    assert pii == 4  # 2 IDs, 1 phone, 1 email


@pytest.mark.parametrize("mode", ["vector", "keyword_raw", "keyword", "hybrid", "hybrid_raw"])
def test_all_modes_return_results(mode):
    from app.retrieval import search

    out = search("ערבות בנקאית לשוכר", mode=mode, top_k=5)
    assert out["results"], mode
    assert len(out["results"]) <= 5


def test_prefix_handling_helps_keyword():
    from app.retrieval import search

    # "בגרייס" never appears as-is; the doc says "גרייס"
    raw = search("בגרייס", mode="keyword_raw")
    heb = search("בגרייס", mode="keyword")
    assert raw["results"] == []
    assert heb["results"][0]["key"] == "lease_alon_hayam_tower#5"


def test_hybrid_has_rrf_and_cache_hit():
    from app.retrieval import search

    q = "כמה עולה הזזת קיר גבס בגני הפרחים"
    first = search(q, mode="hybrid")
    second = search(q, mode="hybrid")
    assert first["results"][0]["rrf"] is not None
    assert second["cache_hit"] is True
    assert second["embedding_tokens"] == 0
    assert any(r["doc_id"] == "spec_ganei_haprahim" for r in first["results"])
