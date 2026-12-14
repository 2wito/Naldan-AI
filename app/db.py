"""PostgreSQL + pgvector: connection pool and schema."""
import psycopg
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool

from app.config import EMBEDDING_DIM, settings

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS documents (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    doc_type    TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS chunks (
    id           SERIAL PRIMARY KEY,
    doc_id       TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    section      INT NOT NULL,
    heading      TEXT NOT NULL,
    content      TEXT NOT NULL,
    search_text  TEXT NOT NULL,
    tsv_raw      TSVECTOR NOT NULL,
    tsv_heb      TSVECTOR NOT NULL,
    embedding    VECTOR({EMBEDDING_DIM}) NOT NULL,
    token_count  INT NOT NULL,
    suspicious   BOOLEAN NOT NULL DEFAULT FALSE,
    pii_count    INT NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_tsv_raw_gin ON chunks USING gin (tsv_raw);
CREATE INDEX IF NOT EXISTS chunks_tsv_heb_gin ON chunks USING gin (tsv_heb);

CREATE TABLE IF NOT EXISTS deals (
    id            SERIAL PRIMARY KEY,
    city          TEXT NOT NULL,
    neighborhood  TEXT NOT NULL,
    rooms         INT NOT NULL,
    sqm           INT NOT NULL,
    floor         INT NOT NULL,
    price         BIGINT NOT NULL,
    deal_date     DATE NOT NULL
);
CREATE INDEX IF NOT EXISTS deals_city_idx ON deals (city);

CREATE TABLE IF NOT EXISTS meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- Folders. "demo" holds the built-in sample documents.
CREATE TABLE IF NOT EXISTS collections (
    name        TEXT PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO collections (name) VALUES ('demo') ON CONFLICT DO NOTHING;
ALTER TABLE collections ADD COLUMN IF NOT EXISTS icon TEXT;  -- an emoji the user picked, or NULL

-- Upload support, added in place (IF NOT EXISTS) so existing databases keep their data.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS collection TEXT NOT NULL DEFAULT 'demo';
ALTER TABLE documents ADD COLUMN IF NOT EXISTS source     TEXT NOT NULL DEFAULT 'seed';  -- seed | upload
ALTER TABLE documents ADD COLUMN IF NOT EXISTS filename   TEXT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS language   TEXT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS summary    TEXT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS tags       TEXT[] NOT NULL DEFAULT '{{}}';
-- Extracted fields + the quote that backs each one + whether the quote was found in the text.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS fields     JSONB NOT NULL DEFAULT '{{}}';
-- Full text of uploads, so they can be re-chunked/re-embedded if the embedding model changes.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS raw_text   TEXT;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS sha256     TEXT;
-- The uploaded file as it was (PDF, image, Word, text), for "view the original". Max 5MB a file.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS original   BYTEA;
-- How the upload was processed (parser, chunking, tokens, cost): shown in the UI.
ALTER TABLE documents ADD COLUMN IF NOT EXISTS processing JSONB;
CREATE INDEX IF NOT EXISTS documents_collection_idx ON documents (collection);

-- Chat history. user_key = the signed-in user (Easy Auth) or "anon:<browser id>" while the site is open.
CREATE TABLE IF NOT EXISTS chat_sessions (
    id              TEXT PRIMARY KEY,
    user_key        TEXT NOT NULL,
    title           TEXT,                                   -- a name the user gave; NULL = show the first question
    first_question  TEXT NOT NULL,
    started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    ended_at        TIMESTAMPTZ NOT NULL DEFAULT now()      -- time of the last question
);
CREATE INDEX IF NOT EXISTS chat_sessions_user_idx ON chat_sessions (user_key, ended_at DESC);
CREATE TABLE IF NOT EXISTS chat_turns (
    id          BIGSERIAL PRIMARY KEY,
    session_id  TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    question    TEXT NOT NULL,
    response    JSONB NOT NULL,                             -- answer, citations and trace (without the raw messages)
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS chat_turns_session_idx ON chat_turns (session_id, id);

-- Application log (app/logbook.py). No user content: codes, numbers, and a short user hash.
CREATE TABLE IF NOT EXISTS app_logs (
    id           BIGSERIAL PRIMARY KEY,
    ts           TIMESTAMPTZ NOT NULL,
    level        TEXT NOT NULL,
    category     TEXT NOT NULL,
    code         TEXT NOT NULL,
    message      TEXT NOT NULL DEFAULT '',
    request_id   TEXT,
    user_tag     TEXT,
    duration_ms  REAL,
    status       INT,
    details      JSONB NOT NULL DEFAULT '{{}}'
);
CREATE INDEX IF NOT EXISTS app_logs_ts_idx ON app_logs (ts DESC);
CREATE INDEX IF NOT EXISTS app_logs_request_idx ON app_logs (request_id);

-- E-mails sent, for the per-user and per-site hourly limits.
CREATE TABLE IF NOT EXISTS mail_sends (
    id        BIGSERIAL PRIMARY KEY,
    user_key  TEXT NOT NULL,
    sent_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS mail_sends_idx ON mail_sends (sent_at);
"""

_pool: ConnectionPool | None = None


def init_db() -> None:
    """Create the extension first (register_vector needs the type), then the schema."""
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
        register_vector(conn)
        conn.execute(SCHEMA)


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            settings.database_url, min_size=1, max_size=5, configure=register_vector, open=True
        )
    return _pool


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


def get_meta(conn, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = %s", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta (key, value) VALUES (%s, %s) "
        "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value",
        (key, value),
    )
