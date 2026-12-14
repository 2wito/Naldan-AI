"""Retrieval: vector, keyword (raw / Hebrew-aware) and hybrid (RRF)."""
import time
from functools import lru_cache

import numpy as np

from app import db, hebrew
from app.llm import embed_texts

MODES = ["vector", "keyword_raw", "keyword", "hybrid", "hybrid_raw"]
CANDIDATES = 20
RRF_K = 60

# Which methods each mode uses. Keys of the method dict are what the UI shows.
MODE_METHODS = {
    "vector": ["vector"],
    "keyword_raw": ["keyword_raw"],
    "keyword": ["keyword"],
    "hybrid": ["vector", "keyword"],
    "hybrid_raw": ["vector", "keyword_raw"],
}


@lru_cache(maxsize=256)
def _cached_query_embedding(text: str) -> tuple[np.ndarray, int]:
    vecs, tokens = embed_texts([text])
    return vecs[0], tokens


def embed_query(text: str) -> tuple[np.ndarray, int, bool]:
    """Returns (vector, tokens billed, cache_hit)."""
    hits_before = _cached_query_embedding.cache_info().hits
    vec, tokens = _cached_query_embedding(text)
    hit = _cached_query_embedding.cache_info().hits > hits_before
    return vec, (0 if hit else tokens), hit


def rrf_fuse(ranked_lists: dict[str, list[int]], k: int = RRF_K) -> dict[int, float]:
    """Reciprocal Rank Fusion: score(d) = sum over lists of 1 / (k + rank), rank starts at 1."""
    scores: dict[int, float] = {}
    for ids in ranked_lists.values():
        for rank, cid in enumerate(ids, start=1):
            scores[cid] = scores.get(cid, 0.0) + 1.0 / (k + rank)
    return scores


def _scope(collection: str | None, doc_id) -> tuple[str, list]:
    """WHERE clause restricting chunks to a folder, one document, or a few chosen documents."""
    if isinstance(doc_id, (list, tuple)):
        return "c.doc_id = ANY(%s)", [list(doc_id)]
    if doc_id:
        return "c.doc_id = %s", [doc_id]
    if collection:
        return "c.doc_id IN (SELECT id FROM documents WHERE collection = %s)", [collection]
    return "TRUE", []


def _vector_search(conn, vec, where: str = "TRUE", params: list | None = None) -> list[tuple[int, float]]:
    # ORDER BY the distance alias still uses the HNSW index. The vector is sent
    # once, in binary: sending it twice as text was ~40 KB per query and hit
    # TCP delayed-ACK stalls (~40 ms) on Windows.
    params = params or []
    if where == "TRUE":
        rows = conn.execute(
            "SELECT c.id, c.embedding <=> %s AS dist FROM chunks c ORDER BY dist LIMIT %s",
            (vec, CANDIDATES),
            binary=True,
        ).fetchall()
    else:
        # With a filter, HNSW finds its nearest neighbours first and filters after,
        # so a small folder can come back nearly empty. The corpus is small: an
        # exact scan of the filtered rows is fast and never misses.
        with conn.transaction():
            conn.execute("SET LOCAL enable_indexscan = off")
            rows = conn.execute(
                f"SELECT c.id, c.embedding <=> %s AS dist FROM chunks c WHERE {where} ORDER BY dist LIMIT %s",
                (vec, *params, CANDIDATES),
                binary=True,
            ).fetchall()
    return [(r[0], 1.0 - float(r[1])) for r in rows]  # cosine similarity = 1 - distance


def _keyword_search(conn, terms: list[str], column: str, where: str = "TRUE", params: list | None = None) -> list[tuple[int, float]]:
    if not terms:
        return []
    # Terms contain only letters/digits (see hebrew.TOKEN_RE), so building the
    # tsquery string is safe; it is still passed as a bound parameter.
    tsquery = " | ".join(terms)
    assert column in ("tsv_raw", "tsv_heb")
    rows = conn.execute(
        f"""SELECT c.id, ts_rank(c.{column}, q) AS score
            FROM chunks c, to_tsquery('simple', %s) q
            WHERE c.{column} @@ q AND {where}
            ORDER BY score DESC, c.id LIMIT %s""",
        (tsquery, *(params or []), CANDIDATES),
    ).fetchall()
    return [(r[0], float(r[1])) for r in rows]


def search(query: str, mode: str = "hybrid", top_k: int = 5,
           collection: str | None = None, doc_id=None) -> dict:
    """collection / doc_id restrict the search to one folder, one document, or a list of documents."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode}")
    where, wparams = _scope(collection, doc_id)
    methods = MODE_METHODS[mode]
    analysis = hebrew.analyze_query(query)
    timings = {"embedding_ms": 0.0, "db_ms": 0.0}
    emb_tokens, cache_hit = 0, None

    vec = None
    if "vector" in methods:
        t = time.perf_counter()
        vec, emb_tokens, cache_hit = embed_query(query)
        timings["embedding_ms"] = (time.perf_counter() - t) * 1000

    t = time.perf_counter()
    method_results: dict[str, list[tuple[int, float]]] = {}
    with db.pool().connection() as conn:
        if "vector" in methods:
            method_results["vector"] = _vector_search(conn, vec, where, wparams)
        if "keyword" in methods:
            method_results["keyword"] = _keyword_search(conn, analysis["expanded"], "tsv_heb", where, wparams)
        if "keyword_raw" in methods:
            method_results["keyword_raw"] = _keyword_search(conn, analysis["keywords"], "tsv_raw", where, wparams)

        # Final ranking: single method -> its own order; two methods -> RRF.
        if len(methods) == 1:
            ordered = [cid for cid, _ in method_results[methods[0]]]
            rrf = {}
        else:
            rrf = rrf_fuse({m: [cid for cid, _ in res] for m, res in method_results.items()})
            ordered = sorted(rrf, key=lambda c: (-rrf[c], c))
        top_ids = ordered[:top_k]

        details = {}
        if top_ids:
            rows = conn.execute(
                """SELECT c.id, c.doc_id, d.title, c.section, c.heading, c.content,
                          c.suspicious, c.pii_count, c.token_count, d.collection
                   FROM chunks c JOIN documents d ON d.id = c.doc_id
                   WHERE c.id = ANY(%s)""",
                (top_ids,),
            ).fetchall()
            details = {r[0]: r for r in rows}
    timings["db_ms"] = (time.perf_counter() - t) * 1000

    # Per-method score and rank lookup for the UI table.
    lookup = {
        m: {cid: (score, rank) for rank, (cid, score) in enumerate(res, start=1)}
        for m, res in method_results.items()
    }
    results = []
    for final_rank, cid in enumerate(top_ids, start=1):
        r = details[cid]
        scores = {}
        for m in methods:
            score, rank = lookup[m].get(cid, (None, None))
            scores[m] = {"score": None if score is None else round(score, 4), "rank": rank}
        results.append({
            "rank": final_rank,
            "chunk_id": cid,
            "doc_id": r[1],
            "title": r[2],
            "section": r[3],
            "heading": r[4],
            "content": r[5],
            "suspicious": r[6],
            "pii_count": r[7],
            "token_count": r[8],
            "collection": r[9],
            "key": f"{r[1]}#{r[3]}",
            "scores": scores,
            "rrf": round(rrf[cid], 5) if rrf else None,
        })

    return {
        "mode": mode,
        "methods": methods,
        "scope": {"collection": collection, "doc_id": doc_id, "exact_scan": where != "TRUE"},
        "query_analysis": analysis,
        "results": results,
        "candidates": {m: len(res) for m, res in method_results.items()},
        "embedding_tokens": emb_tokens,
        "cache_hit": cache_hit,
        "timings": {k: round(v, 1) for k, v in timings.items()},
    }
