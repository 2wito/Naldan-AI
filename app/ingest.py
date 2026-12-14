"""Ingestion: docs -> chunks -> embeddings -> Postgres. Also loads deals.csv.

Two sources:
- seed:   data/docs/*.md, collection "demo", loaded at startup.
- upload: files uploaded in the UI (ingest_upload), stored with their full text so
          they survive re-ingestion when the embedding model changes.

CLI: python -m app.ingest --reset
At app startup, ensure_ingested() runs automatically.
"""
import argparse
import csv
import hashlib
import json
import time
import uuid

from psycopg.types.json import Jsonb

from app import db, hebrew
from app.chunking import chunk_text, parse_document
from app.config import DATA_DIR, DOCS_DIR, settings
from app.extraction import extract_fields
from app.llm import embed_texts, embedding_signature
from app.ocr import ocr_cost
from app.parsing import detect_language, extract_text
from app.security import detect_injection, mask_pii
from app.tokens import count_tokens, embedding_cost

INGEST_LOCK_ID = 727001  # arbitrary constant for pg_advisory_lock
SEED_COLLECTION = "demo"
MAX_CHUNKS_PER_UPLOAD = 200
ORIGINALS_DIR = DOCS_DIR / "originals"
# Bump to clear every uploaded file and user folder once, on the next start (see ensure_ingested).
CONTENT_VERSION = "2"


def seed_original(doc_id: str):
    """The file a sample document is shown as: a rendered PDF, Word file or scan
    (scripts/make_seed_originals.py), else its Markdown source. Never a path outside data/docs."""
    for ext in (".pdf", ".scan.pdf", ".docx"):
        path = (ORIGINALS_DIR / f"{doc_id}{ext}").resolve()
        if path.parent == ORIGINALS_DIR.resolve() and path.exists():
            return path
    path = (DOCS_DIR / f"{doc_id}.md").resolve()
    return path if path.parent == DOCS_DIR.resolve() and path.exists() else None


class UploadError(ValueError):
    """Shown to the user as is."""


def _chunk_rows(doc_id: str, chunks) -> list[dict]:
    rows = []
    for ch in chunks:
        raw_text, heb_text = hebrew.index_text(ch.content)
        masked, pii = mask_pii(ch.content)
        rows.append({
            "doc_id": doc_id, "chunk": ch, "raw": raw_text, "heb": heb_text,
            "suspicious": bool(detect_injection(ch.content)),
            "pii_count": sum(pii.values()),
            # Embed the masked text: PII never leaves to the embedding API.
            "embed_input": masked,
        })
    return rows


def _insert_chunks(conn, rows: list[dict], vectors) -> None:
    for r, vec in zip(rows, vectors):
        ch = r["chunk"]
        conn.execute(
            """INSERT INTO chunks (doc_id, section, heading, content, search_text,
                   tsv_raw, tsv_heb, embedding, token_count, suspicious, pii_count)
               VALUES (%s, %s, %s, %s, %s, to_tsvector('simple', %s), to_tsvector('simple', %s),
                       %s, %s, %s, %s)""",
            (r["doc_id"], ch.section, ch.heading, ch.content, r["heb"],
             r["raw"], r["heb"], vec, count_tokens(ch.content), r["suspicious"], r["pii_count"]),
        )


def ingest(reset: bool = False) -> dict:
    """Load the seed documents (collection 'demo') and the deals. Uploads are not touched."""
    t0 = time.perf_counter()
    db.init_db()
    docs = [parse_document(p.stem, p.read_text(encoding="utf-8")) for p in sorted(DOCS_DIR.glob("*.md"))]
    rows = [r for doc in docs for r in _chunk_rows(doc.doc_id, doc.chunks)]
    vectors, emb_tokens = embed_texts([r["embed_input"] for r in rows])

    with db.pool().connection() as conn:
        if reset:
            conn.execute("DELETE FROM documents WHERE source = 'seed'")  # chunks cascade
        for doc in docs:
            original = seed_original(doc.doc_id)
            conn.execute(
                """INSERT INTO documents (id, title, doc_type, collection, source, language, filename)
                   VALUES (%s, %s, %s, %s, 'seed', 'he', %s)
                   ON CONFLICT (id) DO UPDATE SET title = EXCLUDED.title, doc_type = EXCLUDED.doc_type,
                       filename = EXCLUDED.filename""",
                (doc.doc_id, doc.title, doc.doc_type, SEED_COLLECTION, original.name if original else None),
            )
            conn.execute("DELETE FROM chunks WHERE doc_id = %s", (doc.doc_id,))
        _insert_chunks(conn, rows, vectors)
        n_deals = _load_deals(conn)
        db.set_meta(conn, "embedding_signature", embedding_signature())
        db.set_meta(conn, "seed_signature", seed_signature())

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


def reembed_uploads() -> int:
    """After an embedding-model change: re-chunk and re-embed uploads from their stored text.
    Extracted fields are kept (they do not depend on the embedding model)."""
    with db.pool().connection() as conn:
        docs = conn.execute(
            "SELECT id, title, language, raw_text FROM documents WHERE source = 'upload' AND raw_text IS NOT NULL"
        ).fetchall()
    for doc_id, title, language, raw_text in docs:
        chunks, _ = chunk_text(title, raw_text, language or "he")
        rows = _chunk_rows(doc_id, chunks)
        vectors, _ = embed_texts([r["embed_input"] for r in rows])
        with db.pool().connection() as conn:
            conn.execute("DELETE FROM chunks WHERE doc_id = %s", (doc_id,))
            _insert_chunks(conn, rows, vectors)
    return len(docs)


def clear_old_uploads(conn) -> int | None:
    """Once per CONTENT_VERSION: delete every uploaded document and every folder except the
    sample folder, so the site starts clean with the new sample documents. Returns how many
    documents were deleted, or None when this version already ran."""
    if db.get_meta(conn, "content_version") == CONTENT_VERSION:
        return None
    n = conn.execute("DELETE FROM documents WHERE source = 'upload'").rowcount  # chunks cascade
    conn.execute("DELETE FROM collections WHERE name <> %s", (SEED_COLLECTION,))
    db.set_meta(conn, "content_version", CONTENT_VERSION)
    return n


def seed_signature() -> str:
    """Hash of the sample documents and the deals table: when they change, the next start reloads them."""
    import hashlib

    h = hashlib.sha256()
    for path in sorted(DOCS_DIR.glob("*.md")) + [DATA_DIR / "deals.csv"]:
        h.update(path.name.encode())
        h.update(path.read_bytes())
    return h.hexdigest()[:16]


def ensure_ingested() -> dict | None:
    """Startup hook: ingest if empty, or re-ingest if the embedding provider or the sample content changed."""
    db.init_db()
    # Several gunicorn workers start at once: an advisory lock lets only one ingest.
    with db.pool().connection() as conn:
        conn.autocommit = True
        conn.execute("SELECT pg_advisory_lock(%s)", (INGEST_LOCK_ID,))
        try:
            cleared = clear_old_uploads(conn)
            seed = conn.execute("SELECT count(*) FROM documents WHERE source = 'seed'").fetchone()[0]
            stored = db.get_meta(conn, "embedding_signature")
            content_changed = db.get_meta(conn, "seed_signature") != seed_signature()
            if seed == 0 or stored != embedding_signature() or cleared is not None or content_changed:
                result = ingest(reset=True)
                if content_changed:
                    result["sample_content_replaced"] = True
                if stored != embedding_signature():
                    result["uploads_reembedded"] = reembed_uploads()
                if cleared is not None:
                    result["cleared_uploads"] = cleared
                return result
            return None
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (INGEST_LOCK_ID,))
            conn.autocommit = False


def ingest_upload(filename: str, data: bytes, collection: str) -> dict:
    """Full pipeline for one uploaded file. Returns the stored document with a processing trace."""
    t0 = time.perf_counter()
    steps = []

    t = time.perf_counter()
    parsed = extract_text(filename, data)  # raises ParseError with a Hebrew message
    language = detect_language(parsed.text)
    ocr_cost_usd = 0.0
    if parsed.ocr:  # scanned file: OCR is its own step, with confidence and cost
        r = parsed.ocr
        ocr_cost_usd = ocr_cost(r.pages)
        steps.append({"step": "ocr", "model": "prebuilt-read", "pages": r.pages, "words": r.words,
                      "avg_confidence": r.avg_confidence, "low_confidence_words": r.low_confidence_words,
                      "cost_usd": round(ocr_cost_usd, 6), "ms": r.ms})
    steps.append({"step": "parse", "kind": parsed.kind, "pages": parsed.pages, "chars": len(parsed.text),
                  "language": language, "notes": parsed.notes, "ms": round((time.perf_counter() - t) * 1000, 1)})

    sha = hashlib.sha256(parsed.text.encode("utf-8")).hexdigest()
    with db.pool().connection() as conn:
        dup = conn.execute(
            "SELECT id, title FROM documents WHERE sha256 = %s AND collection = %s", (sha, collection)
        ).fetchone()
    if dup:
        raise UploadError(f"המסמך כבר נמצא בתיקייה הזו ({dup[1]}).")

    # Extraction reads the masked text: phone numbers, emails and IDs never reach the model.
    masked_text, pii_counts = mask_pii(parsed.text)
    extraction = extract_fields(masked_text, filename, language)
    steps.append({"step": "extract", "model": extraction["model"], "input_tokens": extraction["usage"]["input"],
                  "output_tokens": extraction["usage"]["output"], "estimated": extraction["usage"]["estimated"],
                  "cost_usd": extraction["cost_usd"], "ms": extraction["latency_ms"],
                  "fields": len(extraction["fields"]), "verified": extraction["verified"],
                  "unverified": extraction["unverified"], "pii_masked": pii_counts})

    t = time.perf_counter()
    title = extraction["title"]
    chunks, strategy = chunk_text(title, parsed.text, language)
    if len(chunks) > MAX_CHUNKS_PER_UPLOAD:
        raise UploadError(f"המסמך ארוך מדי ({len(chunks)} קטעים). המקסימום הוא {MAX_CHUNKS_PER_UPLOAD}.")
    doc_id = "up_" + uuid.uuid4().hex[:10]
    rows = _chunk_rows(doc_id, chunks)
    steps.append({"step": "chunk", "strategy": strategy, "chunks": len(rows),
                  "tokens": sum(count_tokens(c.content) for c in chunks),
                  "suspicious": sum(r["suspicious"] for r in rows),
                  "ms": round((time.perf_counter() - t) * 1000, 1)})

    t = time.perf_counter()
    vectors, emb_tokens = embed_texts([r["embed_input"] for r in rows])
    steps.append({"step": "embed", "model": settings.embedding_model,
                  "tokens": emb_tokens, "cost_usd": embedding_cost(emb_tokens),
                  "ms": round((time.perf_counter() - t) * 1000, 1)})

    processing = {
        "steps": steps,
        "total_cost_usd": round(extraction["cost_usd"] + embedding_cost(emb_tokens) + ocr_cost_usd, 8),
        "total_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
    fields_doc = {"fields": extraction["fields"], "other_fields": extraction["other_fields"]}
    with db.pool().connection() as conn:
        conn.execute(
            """INSERT INTO documents (id, title, doc_type, collection, source, filename, language,
                   summary, tags, fields, raw_text, sha256, processing, original)
               VALUES (%s, %s, %s, %s, 'upload', %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (doc_id, title, extraction["doc_type"], collection, filename, language, extraction["summary"],
             extraction["tags"], Jsonb(fields_doc), parsed.text, sha, Jsonb(processing), data),
        )
        _insert_chunks(conn, rows, vectors)
    return {"id": doc_id, "title": title, "processing": processing}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ingest documents and deals into Postgres")
    parser.add_argument("--reset", action="store_true", help="delete seed documents before ingesting")
    args = parser.parse_args()
    print(json.dumps(ingest(reset=args.reset), ensure_ascii=False))
    db.close_pool()
