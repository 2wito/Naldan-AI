"""FastAPI app: JSON API under /api, static frontend at /."""
import logging
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import db
from app.agent import run_chat
from app.config import ROOT, deployment_info, settings
from app.ingest import ensure_ingested
from app.retrieval import MODES, search
from app.tokens import ENCODING_NAME, count_tokens, token_breakdown

log = logging.getLogger("nadlan")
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


# --- Auth: App Service Easy Auth injects this header after login -------------
def current_user(request: Request) -> str | None:
    return request.headers.get("X-MS-CLIENT-PRINCIPAL-NAME")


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
        "deployment": deployment_info(),
    }


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    mode: Mode = "hybrid"
    temperature: float = Field(0.2, ge=0, le=2)
    top_k: int = Field(5, ge=1, le=10)
    defenses: bool = True


@api.post("/chat")
def chat(req: ChatRequest):
    return run_chat(req.question, req.mode, req.temperature, req.top_k, req.defenses)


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
def documents():
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT d.id, d.title, d.doc_type, count(c.id), coalesce(sum(c.token_count), 0),
                      count(*) FILTER (WHERE c.suspicious), coalesce(sum(c.pii_count), 0)
               FROM documents d LEFT JOIN chunks c ON c.doc_id = d.id
               GROUP BY d.id ORDER BY d.id"""
        ).fetchall()
    keys = ["id", "title", "doc_type", "chunks", "tokens", "suspicious_chunks", "pii_count"]
    return [dict(zip(keys, r)) for r in rows]


@api.get("/documents/{doc_id}")
def document(doc_id: str):
    with db.pool().connection() as conn:
        doc = conn.execute("SELECT id, title, doc_type FROM documents WHERE id = %s", (doc_id,)).fetchone()
        if not doc:
            raise HTTPException(404, "document not found")
        chunks = conn.execute(
            """SELECT id, section, heading, content, token_count, suspicious, pii_count, search_text
               FROM chunks WHERE doc_id = %s ORDER BY section""",
            (doc_id,),
        ).fetchall()
    ckeys = ["id", "section", "heading", "content", "token_count", "suspicious", "pii_count", "search_text"]
    return {"id": doc[0], "title": doc[1], "doc_type": doc[2], "chunks": [dict(zip(ckeys, c)) for c in chunks]}


app.include_router(public)
app.include_router(api)

STATIC_DIR = ROOT / "static"
if STATIC_DIR.exists():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
