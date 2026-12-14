"""FastAPI app: JSON API under /api, static frontend at /."""
import logging
import time
import uuid
from urllib.parse import quote
from contextlib import asynccontextmanager
from typing import Literal

import re

from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import db, history, logbook, mailer, mcp_web, ratelimit
from app.agent import run_chat
from app.config import DOCS_DIR, ROOT, deployment_info, settings
from app.ingest import SEED_COLLECTION, UploadError, ensure_ingested, ingest_upload, seed_original
from app.ocr import ocr_available
from app.parsing import ALLOWED_EXTENSIONS, ParseError, docx_paragraphs
from app.retrieval import MODES, search
from app.tokens import ENCODING_NAME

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
    logbook.install_handler()
    logbook.start_writer()
    logbook.event("app.startup", f"provider={settings.provider}",
                  details={"provider": settings.provider, "chat_model": settings.chat_model,
                           "require_auth": settings.require_auth, "web_search": settings.web_search_enabled,
                           "mail": mailer.configured()})
    t = time.perf_counter()
    try:
        app.state.startup["ingest"] = ensure_ingested()
        logbook.event("app.ingest", duration_ms=(time.perf_counter() - t) * 1000,
                      details=app.state.startup["ingest"] if isinstance(app.state.startup["ingest"], dict) else {})
    except Exception as e:  # keep serving so /api/health can explain the problem
        app.state.startup["error"] = str(e)
        logbook.event("app.ingest_failed", str(e), details=logbook.exception_details(e))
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


# --- Rate limiting (app/ratelimit.py) -------------------------------------------
def rate_identity(request: Request) -> str:
    """Who a limit counts against: the signed-in user, else the calling IP. Never X-Client-Id:
    the browser chooses it, so a script could pick a new one for every request."""
    if settings.require_auth:
        pid = request.headers.get("X-MS-CLIENT-PRINCIPAL-ID") or request.headers.get("X-MS-CLIENT-PRINCIPAL-NAME")
        if pid:
            return "user:" + pid
    return "ip:" + ratelimit.client_ip(request, settings.trust_proxy)


class RateLimited(Exception):
    def __init__(self, decision: ratelimit.Decision):
        self.decision = decision


def _refusal_response(d: ratelimit.Decision) -> JSONResponse:
    rl = ratelimit.limiter()
    return JSONResponse(ratelimit.refusal_body(d, rl.policies[d.policy]), status_code=d.status,
                        headers=ratelimit.headers(d))


def limits(*names: str):
    """Route dependency: apply these policies (shortest window first) to the caller."""
    def check(request: Request):
        refusal, tightest = ratelimit.limiter().check(names, rate_identity(request))
        if refusal:
            request.state.ratelimited = True
            raise RateLimited(refusal)
        prev = getattr(request.state, "rl_tightest", None)
        if tightest and (prev is None or tightest.remaining <= prev.remaining):
            request.state.rl_tightest = tightest  # the headers report the limit closest to running out
    return Depends(check)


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
        logbook.event("db.error", type(e).__name__, details=logbook.exception_details(e))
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
                       "server": mcp_web.server_host(), "tool": settings.web_mcp_tool,
                       "domains": mcp_web.PREFERRED_DOMAINS},
        "mail": {"enabled": mailer.configured(), "via": mailer.backend()},
        "rate_limits": ratelimit.limiter().describe(),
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
    # Several documents (2-5), for "compare these contracts". Wins over doc_id.
    doc_ids: list[str] | None = Field(None, max_length=5)
    web: bool = False  # offer the web_search tool (MCP); ignored if the server has no key
    session_id: str | None = Field(None, max_length=40)  # continue this chat; empty = a new chat
    request_id: str | None = Field(None, pattern=r"^[A-Za-z0-9-]{8,40}$")  # lets "stop" find this question


# "Stop" in the chat: the browser drops the request and tells the server which question it was.
# The agent checks before each model call, so a stopped question stops spending; its answer is not kept.
# One worker, so a dict is enough; entries are dropped after 10 minutes.
_stopped: dict[str, float] = {}


def _stop_key(request: Request, rid: str) -> str:
    return f"{user_key(request)}|{rid}"


def _is_stopped(key: str) -> bool:
    return key in _stopped


@api.post("/chat", dependencies=[limits("chat_minute", "chat_day", "chat_site_day")])
def chat(req: ChatRequest, request: Request):
    key = _stop_key(request, req.request_id) if req.request_id else None
    res = run_chat(req.question, req.mode, req.temperature, req.top_k, req.defenses,
                   collection=req.collection or None, doc_id=req.doc_id or None, web=req.web,
                   doc_ids=[d[:40] for d in req.doc_ids] if req.doc_ids else None,
                   should_stop=(lambda: _is_stopped(key)) if key else None)
    if key and (res.get("cancelled") or _is_stopped(key)):
        _stopped.pop(key, None)
        tr = res.get("trace") or {}
        logbook.event("chat.cancelled", details={
            "model_calls": sum(1 for s in tr.get("steps") or [] if s.get("type") == "llm"),
            "cost_usd": (tr.get("totals") or {}).get("cost_usd")})
        return {**res, "cancelled": True, "session": None}
    log_chat(res, req)
    try:  # history must never break the answer itself
        res["session"] = history.save_turn(user_key(request), req.session_id, req.question, res)
        logbook.event("history.saved", details={"session": res["session"]["id"], "turns": res["session"]["turns"]})
    except HTTPException:
        res["session"] = None
    except Exception as e:
        logbook.event("history.failed", type(e).__name__, details=logbook.exception_details(e))
        res["session"] = None
    return res


@api.post("/chat/{rid}/stop")
def chat_stop(rid: str, request: Request):
    if not re.fullmatch(r"[A-Za-z0-9-]{8,40}", rid):
        raise HTTPException(status_code=422, detail="מזהה לא תקין")
    now = time.time()
    for k in [k for k, t in _stopped.items() if now - t > 600]:
        _stopped.pop(k, None)
    if len(_stopped) < 10000:
        _stopped[_stop_key(request, rid)] = now
    return {"stopped": True}


def log_chat(res: dict, req: "ChatRequest") -> None:
    """One chat answer, as events: security, each LLM call and tool, citations, and the outcome."""
    tr = res.get("trace") or {}
    sec = tr.get("security") or {}
    tot = tr.get("totals") or {}
    if not req.defenses:
        logbook.event("security.defenses_off")
    if sec.get("input_flagged") and sec.get("blocked") and not sec.get("azure_content_filter"):
        logbook.event("security.input_blocked", f"{len(sec['input_flagged'])} דפוסים זוהו",
                      details={"patterns": sec["input_flagged"]})
    if sec.get("azure_content_filter"):
        logbook.event("security.azure_filter")
    if sec.get("removed_chunks"):
        logbook.event("security.chunk_removed", f"{len(sec['removed_chunks'])} קטעים הוחלפו",
                      details={"sources": sec["removed_chunks"]})
    pii = {k: v for d in (sec.get("pii_masked") or {}, sec.get("output_pii_masked") or {}) for k, v in d.items() if v}
    if pii:
        logbook.event("security.pii_masked", ", ".join(f"{k}: {v}" for k, v in pii.items()), details=pii)
    for s in tr.get("steps") or []:
        if s.get("type") == "llm":
            logbook.event("llm.call", f"צעד {s['step']} · tool_choice={s['tool_choice']}", duration_ms=s.get("latency_ms"),
                          details={"input_tokens": s.get("input_tokens"), "output_tokens": s.get("output_tokens"),
                                   "cost_usd": s.get("cost_usd"), "tool_calls": [c["name"] for c in s.get("tool_calls") or []]})
            continue
        name = s.get("name")
        grounding = s.get("grounding") or {}
        if s.get("error") and grounding.get("ok") is False:
            logbook.event("tool.grounding_rejected", name, details={"missing": grounding.get("missing")})
        elif s.get("error"):
            logbook.event("tool.error", f"{name}: {s['error']}", duration_ms=s.get("latency_ms"), details={"tool": name})
        else:
            found = len(s.get("results") or s.get("documents") or []) or (s.get("result") or {}).get("count")
            logbook.event("tool.call", name, duration_ms=s.get("latency_ms"),
                          details={"tool": name, "found": found, "db_ms": s.get("db_ms"), "api_ms": s.get("api_ms")})
    if tr.get("rate_limited"):
        logbook.event("llm.rate_limited", details={"steps_done": sum(1 for s in tr.get("steps") or [] if s.get("type") == "llm")})
    cc = tr.get("citation_check") or {}
    if cc.get("dropped"):
        logbook.event("chat.citations_dropped", f"{len(cc['dropped'])} הוסרו", details={"dropped": cc["dropped"]})
    if res.get("blocked") or tr.get("rate_limited"):
        return
    summary = {"steps": sum(1 for s in tr.get("steps") or [] if s.get("type") == "llm"),
               "tools": [s.get("name") for s in tr.get("steps") or [] if s.get("type") == "tool"],
               "citations": len(res.get("citations") or []), "confidence": res.get("confidence"),
               "input_tokens": tot.get("input_tokens"), "output_tokens": tot.get("output_tokens"),
               "cost_usd": tot.get("cost_usd"), "latency_ms": tot.get("latency_ms"), "web": tr.get("web_search")}
    total_ms = (tot.get("latency_ms") or {}).get("total_ms")
    if res.get("found_in_sources"):
        logbook.event("chat.answer", f"{summary['citations']} מקורות · {summary['steps']} צעדים", duration_ms=total_ms, details=summary)
    else:
        logbook.event("chat.not_found", duration_ms=total_ms, details=summary)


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
    logbook.event("history.changed", "שם חדש לשיחה", details={"session": session_id})
    return s


@api.delete("/sessions/{session_id}")
def session_delete(session_id: str, request: Request):
    if not history.delete(user_key(request), session_id):
        raise HTTPException(status_code=404, detail="השיחה לא נמצאה")
    logbook.event("history.changed", "שיחה נמחקה", details={"session": session_id})
    return {"deleted": session_id}


@api.post("/sessions/{session_id}/summary", dependencies=[limits("summary")])
def session_summary(session_id: str, request: Request):
    s = history.summary(user_key(request), session_id)
    if not s:
        raise HTTPException(status_code=404, detail="השיחה לא נמצאה")
    return s


class EmailRequest(BaseModel):
    to: str = Field(min_length=3, max_length=254)


@api.post("/sessions/{session_id}/email", dependencies=[limits("summary")])
def session_email(session_id: str, req: EmailRequest, request: Request):
    """The agent summarises the chat and sends a copy to the address the user typed."""
    to = req.to.strip()
    if not mailer.EMAIL_RE.match(to):
        raise HTTPException(400, "כתובת המייל לא תקינה")
    if not mailer.configured():
        logbook.event("mail.not_configured")
        raise HTTPException(503, "שליחת מיילים עוד לא מוגדרת בשרת. אפשר לפתוח את הסיכום באפליקציית המייל.")
    key = user_key(request)
    try:
        mailer.check_limits(key)
    except mailer.MailError as e:
        logbook.event("mail.limited", str(e), details={"to": mailer.masked(to)})
        raise HTTPException(e.status, str(e)) from e
    s = history.summary(key, session_id)
    if not s:
        raise HTTPException(404, "השיחה לא נמצאה")
    t = time.perf_counter()
    try:
        message_id = mailer.send(to, s["subject"], s["text"], mailer.render_html(s))
    except mailer.MailError as e:
        logbook.event("mail.failed", str(e), duration_ms=(time.perf_counter() - t) * 1000,
                      details={"to": mailer.masked(to), "via": mailer.backend(),
                               **(logbook.exception_details(e.__cause__) if e.__cause__ else {})})
        raise HTTPException(e.status, str(e)) from e
    mailer.record(key)
    logbook.event("mail.sent", f"אל {mailer.masked(to)}", duration_ms=(time.perf_counter() - t) * 1000,
                  details={"to": mailer.masked(to), "via": mailer.backend(), "from": mailer.sender(),
                           "turns": len(s["turns"]), "summary_cost_usd": s["cost_usd"], "message_id": message_id})
    return {"sent": True, "to": to, "subject": s["subject"], "message_id": message_id}


# --- Logs ----------------------------------------------------------------------
@api.get("/logs")
def logs(level: str = "INFO", category: str | None = None, q: str | None = None,
         request_id: str | None = None, limit: int = 300):
    out = logbook.query(level if level in logbook.LEVELS else "INFO", category or None, (q or "").strip()[:100] or None,
                        (request_id or "").strip()[:40] or None, max(1, min(limit, 1000)))
    return {**out, "legend": logbook.legend()}


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    modes: list[Mode] = Field(default_factory=lambda: list(MODES))
    top_k: int = Field(5, ge=1, le=10)


@api.post("/search", dependencies=[limits("light")])
def search_compare(req: SearchRequest):
    return {"query": req.query, "results": {m: search(req.query, m, req.top_k) for m in req.modes}}


class EvalsRequest(BaseModel):
    top_k: int = Field(5, ge=1, le=10)


@api.post("/evals", dependencies=[limits("evals")])
def evals(req: EvalsRequest):
    from app.evals import run_evals

    return run_evals(req.top_k)


@api.get("/documents")
def documents(collection: str | None = None):
    with db.pool().connection() as conn:
        rows = conn.execute(
            """SELECT d.id, d.title, d.doc_type, count(c.id), coalesce(sum(c.token_count), 0),
                      count(*) FILTER (WHERE c.suspicious), coalesce(sum(c.pii_count), 0),
                      d.collection, d.source, d.language, d.tags, d.filename, d.processing, d.original IS NOT NULL
               FROM documents d LEFT JOIN chunks c ON c.doc_id = d.id
               WHERE %(c)s::text IS NULL OR d.collection = %(c)s::text
               GROUP BY d.id ORDER BY d.collection, d.source, d.id""",
            {"c": collection},
        ).fetchall()
    keys = ["id", "title", "doc_type", "chunks", "tokens", "suspicious_chunks", "pii_count",
            "collection", "source", "language", "tags", "filename"]
    return [{**dict(zip(keys, r[:12])), "original": original_kind(r[8], r[11], r[13]),
             "scanned": _scanned(r[8], r[11], r[12])} for r in rows]


# What the original file is, for the viewer: pdf / image / word / text, or None when it was not kept
# (files uploaded before originals were stored).
ORIGINAL_TYPES = {
    ".pdf": ("pdf", "application/pdf"),
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".docx": ("word", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ".txt": ("text", "text/plain"),
    ".md": ("text", "text/plain"),
}


def _ext(filename: str | None) -> str:
    name = (filename or "").lower()
    return name[name.rfind("."):] if "." in name else ""


def original_kind(source: str, filename: str | None, stored: bool) -> str | None:
    if source == "seed":
        return ORIGINAL_TYPES.get(_ext(filename), ("text", None))[0]
    if not stored:
        return None
    return ORIGINAL_TYPES.get(_ext(filename), (None, None))[0]


def _scanned(source: str, filename: str | None, processing) -> bool:
    """Scanned = the text came from an image. Uploads: an OCR step ran. Sample documents: a .scan.pdf original."""
    if source == "seed":
        return (filename or "").endswith(".scan.pdf")
    return any(s.get("step") == "ocr" for s in ((processing or {}).get("steps") or []))


@api.get("/documents/{doc_id}/original")
def document_original(doc_id: str, download: bool = False):
    """The file exactly as it was uploaded. Served with its own type, never sniffed, and sandboxed
    (except PDF, which the browser's PDF viewer cannot show inside a sandbox; it has no scripts we allow)."""
    with db.pool().connection() as conn:
        row = conn.execute("SELECT source, filename, original FROM documents WHERE id = %s", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, "המסמך לא נמצא")
    source, filename, data = row
    if source == "seed":
        path = seed_original(doc_id)  # the rendered PDF / Word / scan, or the Markdown source
        if path is None:
            raise HTTPException(404, "הקובץ המקורי לא נמצא")
        data, filename = path.read_bytes(), path.name
    if data is None:
        raise HTTPException(404, "הקובץ המקורי לא נשמר: הוא הועלה לפני שהאתר התחיל לשמור קבצים מקוריים. אפשר להעלות אותו שוב.")
    kind, mime = ORIGINAL_TYPES.get(_ext(filename), (None, "application/octet-stream"))
    data = bytes(data)
    if kind == "text":  # text files may be old Windows Hebrew: tell the browser which one
        try:
            data.decode("utf-8")
            mime = "text/plain; charset=utf-8"
        except UnicodeDecodeError:
            mime = "text/plain; charset=windows-1255"
    disposition = "attachment" if download or kind == "word" else "inline"
    headers = {
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(filename or doc_id)}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=300",
    }
    if kind != "pdf":
        headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'; style-src 'unsafe-inline'"
    return Response(content=data, media_type=mime, headers=headers)


@api.get("/documents/{doc_id}")
def document(doc_id: str):
    with db.pool().connection() as conn:
        doc = conn.execute(
            """SELECT id, title, doc_type, collection, source, filename, language, summary, tags,
                      fields, processing, original IS NOT NULL FROM documents WHERE id = %s""",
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
    return {**dict(zip(dkeys, doc[:-1])), "original": original_kind(doc[4], doc[5], doc[11]),
            "scanned": _scanned(doc[4], doc[5], doc[10]), "chunks": [dict(zip(ckeys, c)) for c in chunks]}


@api.get("/documents/{doc_id}/word")
def document_word(doc_id: str):
    """A Word original as paragraphs (style + text), so the viewer can draw the page: browsers cannot show .docx."""
    with db.pool().connection() as conn:
        row = conn.execute("SELECT source, filename, original FROM documents WHERE id = %s", (doc_id,)).fetchone()
    if not row:
        raise HTTPException(404, "המסמך לא נמצא")
    source, filename, data = row
    if source == "seed":
        path = seed_original(doc_id)
        data, filename = (path.read_bytes(), path.name) if path else (None, filename)
    if data is None or _ext(filename) != ".docx":
        raise HTTPException(404, "למסמך הזה אין קובץ Word")
    try:
        paragraphs = docx_paragraphs(bytes(data))
    except ParseError as e:
        raise HTTPException(422, str(e)) from e
    return {"id": doc_id, "filename": filename, "paragraphs": paragraphs}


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
            """SELECT c.name, count(d.id), count(d.id) FILTER (WHERE d.source = 'upload'), c.icon
               FROM collections c LEFT JOIN documents d ON d.collection = c.name
               GROUP BY c.name, c.created_at, c.icon
               ORDER BY (c.name = %s) DESC, c.created_at""",
            (SEED_COLLECTION,),
        ).fetchall()
        uploaded = conn.execute("SELECT count(*) FROM documents WHERE source = 'upload'").fetchone()[0]
    return {
        "collections": [{"name": n, "documents": d, "uploads": u, "icon": icon, "builtin": n == SEED_COLLECTION}
                        for n, d, u, icon in rows],
        "limits": {"max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024), "max_uploaded_docs": MAX_UPLOADED_DOCS,
                   "uploaded_docs": uploaded, "extensions": sorted(ALLOWED_EXTENSIONS), "ocr": ocr_available()},
    }


class CollectionRequest(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    icon: str | None = Field(None, max_length=16)  # an emoji; "" clears it


def _clean_icon(icon: str | None) -> str | None:
    """One emoji (it may be several code points: skin tone, ZWJ, variation selector). No text, no markup."""
    if icon is None or not icon.strip():
        return None
    icon = icon.strip()
    if len(icon) > 8 or any(ch.isalnum() or ch.isspace() or ord(ch) < 0x2000 for ch in icon if ch not in "\u200d\ufe0f"):
        raise HTTPException(400, "סמל לתיקייה: אימוג'י אחד בלבד")
    return icon


@api.post("/collections")
def create_collection(req: CollectionRequest):
    name = req.name.strip()
    if not COLLECTION_RE.match(name):
        raise HTTPException(400, "שם תיקייה: עד 40 תווים, אותיות, ספרות, רווח, מקף או קו תחתון")
    icon = _clean_icon(req.icon)
    with db.pool().connection() as conn:
        n = conn.execute("SELECT count(*) FROM collections").fetchone()[0]
        if n >= MAX_COLLECTIONS:
            raise HTTPException(400, f"הגעת למקסימום של {MAX_COLLECTIONS} תיקיות")
        row = conn.execute("INSERT INTO collections (name, icon) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING name",
                           (name, icon)).fetchone()
    if not row:
        raise HTTPException(409, "כבר יש תיקייה בשם הזה")
    return {"name": name, "icon": icon}


@api.patch("/collections/{name}")
def rename_collection(name: str, req: CollectionRequest):
    new = req.name.strip()
    if name == SEED_COLLECTION:
        raise HTTPException(400, "אי אפשר לשנות את השם של תיקיית מסמכי הדוגמה")
    if new == SEED_COLLECTION:
        raise HTTPException(400, "השם הזה שמור לתיקיית מסמכי הדוגמה. בחרו שם אחר.")
    if not COLLECTION_RE.match(new):
        raise HTTPException(400, "שם תיקייה: עד 40 תווים, אותיות, ספרות, רווח, מקף או קו תחתון")
    icon = _clean_icon(req.icon)
    with db.pool().connection() as conn:  # one transaction: folder and its documents move together
        if new != name and conn.execute("SELECT 1 FROM collections WHERE name = %s", (new,)).fetchone():
            raise HTTPException(409, "כבר יש תיקייה בשם הזה")
        if "icon" in req.model_fields_set:  # sent: set it ("" clears); left out: keep the current one
            row = conn.execute("UPDATE collections SET name = %s, icon = %s WHERE name = %s RETURNING icon",
                               (new, icon, name)).fetchone()
        else:
            row = conn.execute("UPDATE collections SET name = %s WHERE name = %s RETURNING icon", (new, name)).fetchone()
        if not row:
            raise HTTPException(404, "התיקייה לא נמצאה")
        icon = row[0]
        moved = conn.execute("UPDATE documents SET collection = %s WHERE collection = %s", (new, name)).rowcount if new != name else 0
    return {"name": new, "icon": icon, "documents": moved}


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


@api.post("/upload", dependencies=[limits("ingest")])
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
        doc = ingest_upload(filename, data, collection)
        pr = doc.get("processing") or {}
        steps = {st["step"]: st for st in pr.get("steps") or []}
        logbook.event("upload.done", f"{doc['title']} · {collection}", duration_ms=pr.get("total_ms"),
                      details={"doc_id": doc["id"], "extension": filename.rsplit(".", 1)[-1].lower()[:8], "bytes": len(data),
                               "ocr": "ocr" in steps, "chunks": (steps.get("chunk") or {}).get("chunks"),
                               "cost_usd": pr.get("total_cost_usd"), "steps_ms": {k: v.get("ms") for k, v in steps.items()}})
        return doc
    except (ParseError, UploadError) as e:
        logbook.event("upload.rejected", str(e), details={"extension": filename.rsplit(".", 1)[-1].lower()[:8], "bytes": len(data)})
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # model / embedding errors: report, do not leak internals
        logbook.event("upload.failed", type(e).__name__, details=logbook.exception_details(e))
        raise HTTPException(502, f"העיבוד נכשל: {type(e).__name__}") from e


app.include_router(public)
app.include_router(api)


def _user_tag(request: Request) -> str:
    if settings.require_auth:
        pid = request.headers.get("X-MS-CLIENT-PRINCIPAL-ID") or request.headers.get("X-MS-CLIENT-PRINCIPAL-NAME")
        if pid:
            return logbook.tag_for("user:" + pid)
    cid = request.headers.get("X-Client-Id", "")
    return logbook.tag_for("anon:" + cid) if CLIENT_ID_RE.match(cid) else ""


@app.exception_handler(StarletteHTTPException)
async def remember_http_error(request: Request, exc: StarletteHTTPException):
    request.state.error_detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    return await http_exception_handler(request, exc)


@app.exception_handler(RateLimited)
async def rate_limited(request: Request, exc: RateLimited):
    return _refusal_response(exc.decision)


@app.exception_handler(RequestValidationError)
async def remember_validation_error(request: Request, exc: RequestValidationError):
    request.state.validation = [{"field": ".".join(str(x) for x in e.get("loc", ())[1:]), "type": e.get("type")}
                                for e in exc.errors()[:10]]
    return await request_validation_exception_handler(request, exc)


QUIET = {("GET", "/api/logs")}  # the logs tab polls itself: do not log the polling


@app.middleware("http")
async def log_requests(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/"):
        return await call_next(request)
    rid = uuid.uuid4().hex[:10]
    logbook.request_id.set(rid)
    logbook.user_tag.set(_user_tag(request))
    t = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception as e:
        ms = (time.perf_counter() - t) * 1000
        logbook.event("http.unhandled", f"{request.method} {path}: {type(e).__name__}", duration_ms=ms, status=500,
                      details=logbook.exception_details(e))
        return JSONResponse({"detail": f"שגיאה פנימית בשרת. מזהה בקשה: {rid}", "request_id": rid}, status_code=500,
                            headers={"X-Request-ID": rid})
    ms = (time.perf_counter() - t) * 1000
    response.headers["X-Request-ID"] = rid
    if (request.method, path) in QUIET or getattr(request.state, "ratelimited", False):
        return response  # 429s are logged by the limiter, at most once per 10 s per user
        return response
    status = response.status_code
    msg = f"{request.method} {path} → {status}"
    detail = getattr(request.state, "error_detail", None)
    if status == 401:
        logbook.event("auth.unauthorized", msg, duration_ms=ms, status=status)
    elif status == 422:
        logbook.event("http.validation", msg, duration_ms=ms, status=status,
                      details={"fields": getattr(request.state, "validation", [])})
    elif status >= 500:
        logbook.event("http.request", msg, level="ERROR", duration_ms=ms, status=status, details={"detail": detail})
    elif status >= 400:
        logbook.event("http.client_error", msg, duration_ms=ms, status=status, details={"detail": detail})
    else:
        logbook.event("http.request", msg, level="DEBUG" if path == "/api/health" else "INFO", duration_ms=ms, status=status)
    return response


@app.middleware("http")
async def revalidate_frontend(request: Request, call_next):
    """No heuristic caching of the page, JS and CSS: after a deploy the browser must not run old code
    against the new API. "no-cache" still allows a cheap 304 via the ETag."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/") and "cache-control" not in response.headers:
        response.headers["Cache-Control"] = "no-cache"
    return response

@app.middleware("http")
async def rate_limit(request: Request, call_next):
    """Outermost layer: a flood is refused here, before logging, the DB or the model.
    /api/health is public: limited per IP. Everything else under /api: per user (or IP)."""
    path = request.url.path
    rl = ratelimit.limiter()
    if not rl.enabled or not path.startswith("/api/"):
        return await call_next(request)
    if path == "/api/health":
        policy, identity = "public", "ip:" + ratelimit.client_ip(request, settings.trust_proxy)
    else:
        policy, identity = "global", rate_identity(request)
    refusal, tightest = await run_in_threadpool(rl.check, (policy,), identity)
    if refusal:
        return _refusal_response(refusal)
    request.state.rl_tightest = tightest
    response = await call_next(request)
    if "RateLimit-Limit" not in response.headers:
        response.headers.update(ratelimit.headers(getattr(request.state, "rl_tightest", None)))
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
