"""FastAPI app: JSON API under /api, static frontend at /."""
import logging
from contextlib import asynccontextmanager
from typing import Literal

import re

from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import db, history, mcp_web
from app.agent import run_chat
from app.config import DOCS_DIR, ROOT, deployment_info, settings
from app.ingest import SEED_COLLECTION, UploadError, ensure_ingested, ingest_upload
from app.ocr import ocr_available
from app.parsing import ALLOWED_EXTENSIONS, ParseError
from app.retrieval import MODES, search
from app.tokens import ENCODING_NAME, count_tokens, token_breakdown

log = logging.getLogger("nadlan")

# Upload limits (the site has no login, so these are the protection).
MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_UPLOADED_DOCS = 30
MAX_COLLECTIONS = 20
COLLECTION_RE = re.compile(r"^[\w\u0590-\u05FF][\w\u0590-\u05FF \-]{0,39}$")
Mode = Literal["vector", "keyword_raw", "keyword", "hybrid", "hybrid_raw"]


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.startup = {"ingest": None, "error": None}
    try:
        app.state.startup["ingest"] = ensure_ingested()
    except Exception as e:  # keep serving so /api/health can explain the problem
        log.exception("startup ingestion failed")
        app.state.startup["error"] = str(e)
    yield
    db.close_pool()


app = FastAPI(title="Nadlan Copilot", lifespan=lifespan)


# --- Auth: App Service Easy Auth injects these headers after login -----------
# They are trusted only when REQUIRE_AUTH is on, i.e. when Easy Auth sits in front of the app;
# on an open site anyone could send them.
def current_user(request: Request) -> str | None:
    return request.headers.get("X-MS-CLIENT-PRINCIPAL-NAME") if settings.require_auth else None


CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9-]{16,64}$")


def user_key(request: Request) -> str:
    """Whose history this is: the signed-in user, or a random id the browser keeps while the site is open."""
    if settings.require_auth:
        pid = request.headers.get("X-MS-CLIENT-PRINCIPAL-ID") or request.headers.get("X-MS-CLIENT-PRINCIPAL-NAME")
        if pid:
            return "user:" + pid
    cid = request.headers.get("X-Client-Id", "")
    if not CLIENT_ID_RE.match(cid):
        raise HTTPException(status_code=400, detail="חסר מזהה דפדפן (X-Client-Id)")
    return "anon:" + cid


def require_user(request: Request) -> str | None:
    user = current_user(request)
    if settings.require_auth and not user:
        raise HTTPException(status_code=401, detail="authentication required")
    return user


public = APIRouter(prefix="/api")
api = APIRouter(prefix="/api", dependencies=[Depends(require_user)])


@public.get("/health")
def health(request: Request):
    status = {"status": "ok", "provider": settings.provider, "startup": request.app.state.startup}
    try:
        with db.pool().connection() as conn:
            status["chunks"] = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
        status["db"] = "ok"
    except Exception as e:
        status.update(status="degraded", db=f"error: {e}")
    return status


@api.get("/me")
def me(request: Request):
    user = current_user(request)
    return {"user": user, "authenticated": user is not None, "require_auth": settings.require_auth}


@api.get("/config")
def config():
    return {
        "provider": settings.provider,
        "chat_model": settings.chat_model,
        "embedding_model": settings.embedding_model,
        "tokenizer": ENCODING_NAME,
        "prices_per_million_usd": {
            "chat_input": settings.price_chat_input,
            "chat_output": settings.price_chat_output,
            "embedding": settings.price_embedding,
            "note": "הערכה בלבד – לאמת מול מחירון Azure",
        },
        "modes": MODES,
        "web_search": {"enabled": settings.web_search_enabled, "configured": settings.web_search_configured,
                       "paused": settings.web_search_configured and not settings.web_search_on,
                       "server": mcp_web.server_host(), "tool": settings.web_mcp_tool},
        "deployment": deployment_info(),
    }


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    mode: Mode = "hybrid"
    temperature: float = Field(0.2, ge=0, le=2)
    top_k: int = Field(5, ge=1, le=10)
    defenses: bool = True
    # Optional scope: search only one folder, or one document.
    collection: str | None = Field(None, max_length=40)
    doc_id: str | None = Field(None, max_length=40)
    web: bool = False  # offer the web_search tool (MCP); ignored if the server has no key
    session_id: str | None = Field(None, max_length=40)  # continue this chat; empty = a new chat


@api.post("/chat")
def chat(req: ChatRequest, request: Request):
    res = run_chat(req.question, req.mode, req.temperature, req.top_k, req.defenses,
                   collection=req.collection or None, doc_id=req.doc_id or None, web=req.web)
    try:  # history must never break the answer itself
        res["session"] = history.save_turn(user_key(request), req.session_id, req.question, res)
    except HTTPException:
        res["session"] = None
    except Exception:
        log.exception("saving chat history failed")
        res["session"] = None
    return res


# --- Chat history, per user ----------------------------------------------------
@api.get("/sessions")
def sessions_list(request: Request):
    return {"sessions": history.list_sessions(user_key(request)), "user": current_user(request)}


@api.get("/sessions/{session_id}")
def session_get(session_id: str, request: Request):
    key = user_key(request)
    turns = history.get_turns(key, session_id)
    if turns is None:
        raise HTTPException(status_code=404, detail="השיחה לא נמצאה")
    return {"session": history.get_session(key, session_id), "turns": turns}


class RenameRequest(BaseModel):
    title: str | None = Field(None, max_length=200)


@api.patch("/sessions/{session_id}")
def session_rename(session_id: str, req: RenameRequest, request: Request):
    s = history.rename(user_key(request), session_id, req.title)
    if not s:
        raise HTTPException(status_code=404, detail="השיחה לא נמצאה")
    return s


@api.delete("/sessions/{session_id}")
def session_delete(session_id: str, request: Request):
    if not history.delete(user_key(request), session_id):
        raise HTTPException(status_code=404, detail="השיחה לא נמצאה")
    return {"deleted": session_id}


@api.post("/sessions/{session_id}/summary")
def session_summary(session_id: str, request: Request):
    s = history.summary(user_key(request), session_id)
    if not s:
        raise HTTPException(status_code=404, detail="השיחה לא נמצאה")
    return s


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    modes: list[Mode] = Field(default_factory=lambda: list(MODES))
    top_k: int = Field(5, ge=1, le=10)


@api.post("/search")
def search_compare(req: SearchRequest):
    return {"query": req.query, "results": {m: search(req.query, m, req.top_k) for m in req.modes}}


class TokensRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=10)


@api.post("/tokens")
def tokens(req: TokensRequest):
    out = []
    for text in req.texts:
        n = count_tokens(text)
        out.append({
            "text": text,
            "chars": len(text),
            "count": n,
            "tokens": token_breakdown(text),
            "input_cost_usd": n * settings.price_chat_input / 1e6,
        })
    return {"encoding": ENCODING_NAME, "items": out}


class EvalsRequest(BaseModel):
    top_k: int = Field(5, ge=1, le=10)


@api.post("/evals")
def evals(req: EvalsRequest):
    from app.evals import run_evals

    return run_evals(req.top_k)


@api.get("/documents")
def documents(collection: str | None = None):
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT d.id, d.title, d.doc_type, count(c.id), coalesce(sum(c.token_count), 0),
                      count(*) FILTER (WHERE c.suspicious), coalesce(sum(c.pii_count), 0),
                      d.collection, d.source, d.language, d.tags, d.filename
               FROM documents d LEFT JOIN chunks c ON c.doc_id = d.id
               WHERE %(c)s::text IS NULL OR d.collection = %(c)s::text
               GROUP BY d.id ORDER BY d.collection, d.source, d.id""",
            {"c": collection},
        ).fetchall()
    keys = ["id", "title", "doc_type", "chunks", "tokens", "suspicious_chunks", "pii_count",
            "collection", "source", "language", "tags", "filename"]
    return [dict(zip(keys, r)) for r in rows]


@api.get("/documents/{doc_id}")
def document(doc_id: str):
    with db.pool().connection() as conn:
        doc = conn.execute(
            """SELECT id, title, doc_type, collection, source, filename, language, summary, tags,
                      fields, processing FROM documents WHERE id = %s""",
            (doc_id,),
        ).fetchone()
        if not doc:
            raise HTTPException(404, "document not found")
        chunks = conn.execute(
            """SELECT id, section, heading, content, token_count, suspicious, pii_count, search_text
               FROM chunks WHERE doc_id = %s ORDER BY section""",
            (doc_id,),
        ).fetchall()
    dkeys = ["id", "title", "doc_type", "collection", "source", "filename", "language", "summary", "tags",
             "fields", "processing"]
    ckeys = ["id", "section", "heading", "content", "token_count", "suspicious", "pii_count", "search_text"]
    return {**dict(zip(dkeys, doc)), "chunks": [dict(zip(ckeys, c)) for c in chunks]}


@api.get("/documents/{doc_id}/text")
def document_text(doc_id: str):
    """The whole document, for reading. Uploads keep their extracted text; seed documents are files."""
    with db.pool().connection() as conn:
        row = conn.execute(
            "SELECT id, title, source, filename, language, raw_text, collection FROM documents WHERE id = %s",
            (doc_id,),
        ).fetchone()
        if not row:
            raise HTTPException(404, "המסמך לא נמצא")
        _, title, source, filename, language, text, collection = row
        if text is None:
            if source == "seed":
                # The id comes from the DB row, and the path must stay inside data/docs.
                path = (DOCS_DIR / f"{doc_id}.md").resolve()
                if path.parent == DOCS_DIR.resolve() and path.exists():
                    text = path.read_text(encoding="utf-8")
            if text is None:  # fall back to the stored chunks
                parts = conn.execute(
                    "SELECT heading, content FROM chunks WHERE doc_id = %s ORDER BY section", (doc_id,)
                ).fetchall()
                text = "\n\n".join(c for _, c in parts)
    return {"id": doc_id, "title": title, "source": source, "filename": filename, "language": language,
            "collection": collection, "text": text, "chars": len(text)}


@api.delete("/documents/{doc_id}")
def delete_document(doc_id: str):
    with db.pool().connection() as conn:
        row = conn.execute("DELETE FROM documents WHERE id = %s AND source = 'upload' RETURNING id", (doc_id,)).fetchone()
        exists = row or conn.execute("SELECT 1 FROM documents WHERE id = %s", (doc_id,)).fetchone()
    if not exists:
        raise HTTPException(404, "המסמך לא נמצא")
    if not row:
        raise HTTPException(403, "אפשר למחוק רק קבצים שהועלו. מסמכי הדוגמה לקריאה בלבד.")
    return {"deleted": doc_id}


# --- Folders and uploads ------------------------------------------------------
@api.get("/collections")
def collections():
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT c.name, count(d.id), count(d.id) FILTER (WHERE d.source = 'upload')
               FROM collections c LEFT JOIN documents d ON d.collection = c.name
               GROUP BY c.name, c.created_at
               ORDER BY (c.name = %s) DESC, c.created_at""",
            (SEED_COLLECTION,),
        ).fetchall()
        uploaded = conn.execute("SELECT count(*) FROM documents WHERE source = 'upload'").fetchone()[0]
    return {
        "collections": [{"name": n, "documents": d, "uploads": u, "builtin": n == SEED_COLLECTION} for n, d, u in rows],
        "limits": {"max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024), "max_uploaded_docs": MAX_UPLOADED_DOCS,
                   "uploaded_docs": uploaded, "extensions": sorted(ALLOWED_EXTENSIONS), "ocr": ocr_available()},
    }


class CollectionRequest(BaseModel):
    name: str = Field(min_length=1, max_length=40)


@api.post("/collections")
def create_collection(req: CollectionRequest):
    name = req.name.strip()
    if not COLLECTION_RE.match(name):
        raise HTTPException(400, "שם תיקייה: עד 40 תווים, אותיות, ספרות, רווח, מקף או קו תחתון")
    with db.pool().connection() as conn:
        n = conn.execute("SELECT count(*) FROM collections").fetchone()[0]
        if n >= MAX_COLLECTIONS:
            raise HTTPException(400, f"הגעת למקסימום של {MAX_COLLECTIONS} תיקיות")
        row = conn.execute("INSERT INTO collections (name) VALUES (%s) ON CONFLICT DO NOTHING RETURNING name", (name,)).fetchone()
    if not row:
        raise HTTPException(409, "כבר יש תיקייה בשם הזה")
    return {"name": name}


@api.patch("/collections/{name}")
def rename_collection(name: str, req: CollectionRequest):
    new = req.name.strip()
    if name == SEED_COLLECTION:
        raise HTTPException(400, "אי אפשר לשנות את השם של תיקיית מסמכי הדוגמה")
    if new == SEED_COLLECTION:
        raise HTTPException(400, "השם הזה שמור לתיקיית מסמכי הדוגמה. בחרו שם אחר.")
    if not COLLECTION_RE.match(new):
        raise HTTPException(400, "שם תיקייה: עד 40 תווים, אותיות, ספרות, רווח, מקף או קו תחתון")
    if new == name:
        return {"name": new, "documents": 0}
    with db.pool().connection() as conn:  # one transaction: folder and its documents move together
        if conn.execute("SELECT 1 FROM collections WHERE name = %s", (new,)).fetchone():
            raise HTTPException(409, "כבר יש תיקייה בשם הזה")
        row = conn.execute("UPDATE collections SET name = %s WHERE name = %s RETURNING name", (new, name)).fetchone()
        if not row:
            raise HTTPException(404, "התיקייה לא נמצאה")
        moved = conn.execute("UPDATE documents SET collection = %s WHERE collection = %s", (new, name)).rowcount
    return {"name": new, "documents": moved}


@api.delete("/collections/{name}")
def delete_collection(name: str):
    if name == SEED_COLLECTION:
        raise HTTPException(400, "אי אפשר למחוק את תיקיית מסמכי הדוגמה")
    with db.pool().connection() as conn:
        docs = conn.execute("DELETE FROM documents WHERE collection = %s RETURNING id", (name,)).fetchall()
        row = conn.execute("DELETE FROM collections WHERE name = %s RETURNING name", (name,)).fetchone()
    if not row:
        raise HTTPException(404, "התיקייה לא נמצאה")
    return {"deleted": name, "documents": len(docs)}


@api.post("/upload")
def upload(file: UploadFile = File(...), collection: str = Form(...)):
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    filename = (file.filename or "upload").replace("\\", "/").rsplit("/", 1)[-1][:120]
    return _ingest_checked(filename, data, collection)


def _ingest_checked(filename: str, data: bytes, collection: str) -> dict:
    """Shared by uploads and sample files: folder checks, limits, then the ingest pipeline."""
    with db.pool().connection() as conn:
        if not conn.execute("SELECT 1 FROM collections WHERE name = %s", (collection,)).fetchone():
            raise HTTPException(404, "התיקייה לא נמצאה")
        if collection == SEED_COLLECTION:
            raise HTTPException(400, "תיקיית מסמכי הדוגמה לקריאה בלבד. צרו תיקייה חדשה להעלאה.")
        uploaded = conn.execute("SELECT count(*) FROM documents WHERE source = 'upload'").fetchone()[0]
    if uploaded >= MAX_UPLOADED_DOCS:
        raise HTTPException(400, f"הגעתם למקסימום של {MAX_UPLOADED_DOCS} קבצים. מחקו קבצים כדי להעלות חדשים.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"הקובץ גדול מ-{MAX_UPLOAD_BYTES // (1024 * 1024)}MB")
    try:
        return ingest_upload(filename, data, collection)
    except (ParseError, UploadError) as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # model / embedding errors: report, do not leak internals
        log.exception("upload failed")
        raise HTTPException(502, f"העיבוד נכשל: {type(e).__name__}") from e


# --- Sample files: fictional documents that go through the same upload pipeline ---------
SAMPLES_DIR = ROOT / "data" / "samples"
SAMPLE_FOLDER = "קבצים לדוגמה"
SAMPLES = {  # file name -> how the UI describes it
    "lease_ramat_gan_he.md": {"title": "חוזה שכירות, רמת גן", "language": "he"},
    "lease_austin_en.pdf": {"title": "Lease agreement, Austin", "language": "en"},
    "sale_herzliya_he.docx": {"title": "חוזה מכר דירה, הרצליה", "language": "he"},
    "maintenance_procedure_en.txt": {"title": "Maintenance procedure", "language": "en"},
    "lease_renewal_scanned_he.pdf": {"title": "נספח חידוש שכירות, סרוק", "language": "he", "requires_ocr": True},
}


@api.get("/samples")
def list_samples():
    out = []
    for name, meta in SAMPLES.items():
        path = SAMPLES_DIR / name
        if path.exists():
            out.append({"name": name, "kind": path.suffix.lstrip(".").upper(), "size": path.stat().st_size, **meta})
    return {"folder": SAMPLE_FOLDER, "files": out, "ocr": ocr_available()}


@api.post("/samples/{name}")
def ingest_sample(name: str, req: CollectionRequest):
    if name not in SAMPLES:  # whitelist: never build a path from user input
        raise HTTPException(404, "קובץ הדוגמה לא נמצא")
    path = SAMPLES_DIR / name
    if not path.exists():
        raise HTTPException(404, "קובץ הדוגמה לא נמצא")
    return _ingest_checked(name, path.read_bytes(), req.name.strip())


app.include_router(public)
app.include_router(api)


@app.middleware("http")
async def revalidate_frontend(request: Request, call_next):
    """No heuristic caching of the page, JS and CSS: after a deploy the browser must not run old code
    against the new API. "no-cache" still allows a cheap 304 via the ETag."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/") and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache"
    return response

STATIC_DIR = ROOT / "static"


@app.get("/", include_in_schema=False)
def index(request: Request):
    """index.html with this site's absolute address filled in: link previews (WhatsApp,
    Slack, iMessage) only accept an absolute og:image URL."""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    if not re.fullmatch(r"[A-Za-z0-9.\-]+(:\d+)?", host or ""):  # never echo a strange Host header
        host = request.url.netloc
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(html.replace("__SITE_URL__", f"{proto}://{host}"))


if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
