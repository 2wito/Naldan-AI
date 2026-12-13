"""Ingestion: docs -> chunks -> embeddings -> Postgres. Also loads deals.csv.

CLI: python -m app.ingest --reset
At app startup, ensure_ingested() runs automatically.
"""
import argparse
import csv
import time

from app import db, hebrew
from app.chunking import parse_document
from app.config import DATA_DIR, DOCS_DIR
from app.llm import embed_texts, embedding_signature
from app.security import detect_injection, mask_pii
from app.tokens import count_tokens

INGEST_LOCK_ID = 727001  # arbitrary constant for pg_advisory_lock


def ingest(reset: bool = False) -> dict:
    t0 = time.perf_counter()
    db.init_db()
    docs = [parse_document(p.stem, p.read_text(encoding="utf-8")) for p in sorted(DOCS_DIR.glob("*.md"))]

    rows = []
    for doc in docs:
        for ch in doc.chunks:
            raw_text, heb_text = hebrew.index_text(ch.content)
            masked, pii = mask_pii(ch.content)
            rows.append({
                "doc": doc, "chunk": ch, "raw": raw_text, "heb": heb_text,
                "suspicious": bool(detect_injection(ch.content)),
                "pii_count": sum(pii.values()),
                # Embed the masked text: PII never leaves to the embedding API.
                "embed_input": masked,
            })

    vectors, emb_tokens = embed_texts([r["embed_input"] for r in rows])

    with db.pool().connection() as conn:
        if reset:
            conn.execute("TRUNCATE chunks, documents, deals RESTART IDENTITY CASCADE")
        for doc in docs:
            conn.execute(
                "INSERT INTO documents (id, title, doc_type) VALUES (%s, %s, %s) "
                "ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, doc_type = EXCLUDED.doc_type",
                (doc.doc_id, doc.title, doc.doc_type),
            )
            conn.execute("DELETE FROM chunks WHERE doc_id = %s", (doc.doc_id,))
        for r, vec in zip(rows, vectors):
            ch = r["chunk"]
            conn.execute(
                """INSERT INTO chunks (doc_id, section, heading, content, search_text,
                       tsv_raw, tsv_heb, embedding, token_count, suspicious, pii_count)
                   VALUES (%s, %s, %s, %s, %s, to_tsvector('simple', %s), to_tsvector('simple', %s),
                           %s, %s, %s, %s)""",
                (r["doc"].doc_id, ch.section, ch.heading, ch.content, r["heb"],
                 r["raw"], r["heb"], vec, count_tokens(ch.content), r["suspicious"], r["pii_count"]),
            )
        n_deals = _load_deals(conn)
        db.set_meta(conn, "embedding_signature", embedding_signature())

    return {
        "documents": len(docs),
        "chunks": len(rows),
        "suspicious_chunks": sum(r["suspicious"] for r in rows),
        "deals": n_deals,
        "embedding_tokens": emb_tokens,
        "seconds": round(time.perf_counter() - t0, 2),
    }


def _load_deals(conn) -> int:
    path = DATA_DIR / "deals.csv"
    conn.execute("TRUNCATE deals RESTART IDENTITY")
    with path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO deals (city, neighborhood, rooms, sqm, floor, price, deal_date) "
            "VALUES (%(city)s, %(neighborhood)s, %(rooms)s, %(sqm)s, %(floor)s, %(price)s, %(deal_date)s)",
            rows,
        )
    return len(rows)


def ensure_ingested() -> dict | None:
    """Startup hook: ingest if empty, or re-ingest if the embedding provider changed."""
    db.init_db()
    # Several gunicorn workers start at once: an advisory lock lets only one ingest.
    with db.pool().connection() as conn:
        conn.autocommit = True
        conn.execute("SELECT pg_advisory_lock(%s)", (INGEST_LOCK_ID,))
        try:
            count = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
            stored = db.get_meta(conn, "embedding_signature")
            if count == 0 or stored != embedding_signature():
                return ingest(reset=True)
            return None
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (INGEST_LOCK_ID,))
            conn.autocommit = False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ingest documents and deals into Postgres")
    parser.add_argument("--reset", action="store_true", help="truncate tables before ingesting")
    args = parser.parse_args()
    print(ingest(reset=args.reset))
    db.close_pool()
