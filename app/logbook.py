"""Structured application log: every event has a code, a level, a category, a Hebrew title and,
for problems, an explanation of what it means and what to do.

- Each API request gets a request id (also sent back as X-Request-ID): all events of one request share it.
- Events go to stdout as JSON lines (App Service log stream), to an in-memory ring, and to the app_logs
  table through a background writer (batched: the DB is in another region, ~30 ms a round trip).
- No user content is logged: no questions, answers or document text. Users appear as a short hash.
"""
import contextvars
import hashlib
import json
import logging
import queue
import sys
import threading
import time
import traceback
from collections import deque
from datetime import datetime, timezone

from app.security import mask_pii

LEVELS = ["DEBUG", "INFO", "SUCCESS", "WARNING", "SECURITY", "ERROR", "CRITICAL"]
RANK = {lv: i for i, lv in enumerate(LEVELS)}

# Legend shown at the top of the logs tab.
LEVEL_INFO = {
    "DEBUG": "פרטים טכניים: כל קריאה למודל ולכל כלי. מוסתר כברירת מחדל.",
    "INFO": "פעולה רגילה שהסתיימה: בקשה, שמירת שיחה, קליטת מסמכים.",
    "SUCCESS": "תוצאה טובה שכדאי לראות: תשובה עם מקורות, קובץ שעובד, מייל שנשלח.",
    "WARNING": "משהו לא כצפוי, אבל המערכת המשיכה: קלט לא תקין, 429, ציטוט שהוסר.",
    "SECURITY": "אירוע אבטחה: הזרקת פרומפט שנחסמה, קטע חשוד שהוסר, הגנות כבויות.",
    "ERROR": "פעולה נכשלה: שירות חיצוני לא ענה, עיבוד קובץ נכשל, מייל לא נשלח.",
    "CRITICAL": "שגיאה שלא נתפסה בקוד (500) או שהשרת לא עלה כמו שצריך.",
}
CATEGORY_INFO = {
    "http": "בקשות לשרת (API)",
    "chat": "הסוכן והתשובות",
    "llm": "קריאות למודל ב-Azure OpenAI",
    "tool": "כלים: חיפוש, עסקאות, שדות, מדד, אינטרנט",
    "security": "הגנות: injection, פרטים אישיים, מסנן Azure",
    "ratelimit": "הגבלת קצב: 429, Redis והגיבוי שלו",
    "upload": "העלאת קבצים, OCR וחילוץ שדות",
    "mail": "שליחת סיכומים במייל",
    "history": "היסטוריית שיחות",
    "auth": "התחברות והרשאות",
    "db": "בסיס הנתונים",
    "system": "השרת עצמו: הפעלה, חריגות, הודעות Python",
}

# code: (category, level, title, what it means / what to do)
EVENTS = {
    "app.startup": ("system", "INFO", "השרת עלה", ""),
    "app.ingest": ("system", "INFO", "מסמכי הדוגמה נבדקו בהפעלה", ""),
    "app.ingest_failed": ("system", "CRITICAL", "קליטת המסמכים בהפעלה נכשלה",
                          "השרת עלה, אבל בלי מסמכים. בדרך כלל ה-DB לא זמין או ש-pgvector לא מאושר. בדקו את /api/health ואת DATABASE_URL."),
    "http.request": ("http", "INFO", "בקשה הסתיימה", ""),
    "http.client_error": ("http", "WARNING", "הבקשה נדחתה",
                          "השרת ענה 4xx: הקלט לא תקין או שהמשאב לא קיים. ההודעה שהמשתמש קיבל מופיעה בפרטים."),
    "http.validation": ("http", "WARNING", "קלט לא עבר את הסכמה (422)",
                        "גוף הבקשה לא התאים למודל Pydantic: שדה חסר, ארוך מדי או מסוג לא נכון. השדות מופיעים בפרטים."),
    "http.unhandled": ("system", "CRITICAL", "חריגה לא מטופלת (500)",
                       "הקוד זרק שגיאה שלא נתפסה, והמשתמש קיבל 500. בפרטים: סוג השגיאה, ההודעה והשורה בקוד. זה באג שצריך לתקן."),
    "auth.unauthorized": ("auth", "WARNING", "בקשה בלי התחברות (401)",
                          "REQUIRE_AUTH פעיל, ובבקשה לא הייתה זהות מ-Easy Auth. בדרך כלל: פג תוקף ההתחברות, או קריאה ישירה ל-API."),
    "chat.answer": ("chat", "SUCCESS", "תשובה עם מקורות", ""),
    "web.search": ("tool", "INFO", "חיפוש באינטרנט דרך MCP", "הסוכן קרא לכלי web_search בשרת ה-MCP. results: כמה תוצאות חזרו."),
    "web.search_failed": ("tool", "ERROR", "החיפוש באינטרנט נכשל",
                          "שרת ה-MCP לא ענה או דחה את הבקשה. 401: המפתח (WEB_MCP_KEY) שגוי או בוטל. 429 או 432: נגמרה מכסת החיפושים "
                          "בחשבון Tavily. שגיאת חיבור: השרת לא זמין. בדיקה: pwsh -File .\\deploy\\setup-web-search.ps1 -Check"),
    "chat.cancelled": ("chat", "INFO", "המשתמש עצר את השאלה",
                       "הסוכן הפסיק לפני הקריאה הבאה למודל, והתשובה לא נשמרה בהיסטוריה. קריאה למודל שכבר רצה בזמן העצירה עדיין עולה כסף: model_calls ו-cost_usd בפרטים."),
    "chat.not_found": ("chat", "INFO", "לא נמצאה תשובה במקורות",
                       "המודל לא מצא מידע, או שבדיקת הציטוטים הסירה את כולם. זה התנהגות נכונה: עדיף מאשר להמציא."),
    "chat.citations_dropped": ("chat", "WARNING", "ציטוטים לא תקפים הוסרו",
                               "המודל ציטט קטע שלא נשלף בפועל. השרת הסיר אותו לפני שהתשובה יצאה."),
    "llm.call": ("llm", "DEBUG", "קריאה למודל", ""),
    "llm.rate_limited": ("llm", "WARNING", "429: מגבלת טוקנים לדקה",
                         "Azure הגביל את קצב הטוקנים של ה-deployment. המשתמש קיבל 'נסו שוב בעוד דקה'. פתרון: להעלות capacity."),
    "tool.call": ("tool", "DEBUG", "כלי הופעל", ""),
    "tool.error": ("tool", "ERROR", "כלי נכשל",
                   "שירות שהכלי תלוי בו לא ענה (הלמ\"ס, שרת MCP) או החזיר שגיאה. המודל קיבל את השגיאה והמשיך בלי הכלי."),
    "tool.grounding_rejected": ("tool", "WARNING", "קלט של כלי נדחה בבדיקת עיגון",
                                "המודל שלח לכלי ערך שלא מופיע במסמכים (למשל תאריך שהמציא). השרת סירב והורה לו לחפש קודם."),
    "security.input_blocked": ("security", "SECURITY", "ניסיון prompt injection נחסם",
                               "השאלה נראתה כמו ניסיון לעקוף את ההוראות, ונחסמה לפני שהגיעה למודל (0 טוקנים)."),
    "security.chunk_removed": ("security", "SECURITY", "קטע חשוד הוסר מהתוצאות",
                               "באחד הקטעים שנשלפו (מסמך או אתר) היה טקסט שנראה כמו הוראות למודל. הוא הוחלף לפני שליחה."),
    "security.azure_filter": ("security", "SECURITY", "מסנן התוכן של Azure חסם",
                              "Prompt Shields של Azure חסם את הבקשה. זו שכבת הגנה של הפלטפורמה, לא של הקוד שלנו."),
    "security.defenses_off": ("security", "WARNING", "שאלה עם הגנות כבויות",
                              "המשתמש כיבה את ההגנות במתג. מיועד להדגמה בלבד."),
    "security.pii_masked": ("security", "INFO", "פרטים אישיים הוסתרו", ""),
    "upload.done": ("upload", "SUCCESS", "קובץ עובד ונשמר", ""),
    "upload.rejected": ("upload", "WARNING", "קובץ נדחה",
                        "הקובץ לא עבר בדיקה: סוג לא נתמך, גדול מדי, סרוק בלי OCR, או מגבלת קבצים. הסיבה בפרטים."),
    "upload.failed": ("upload", "ERROR", "עיבוד קובץ נכשל",
                      "שלב בעיבוד נכשל (OCR, חילוץ שדות או embeddings). סוג השגיאה בפרטים; המשתמש קיבל 502."),
    "mail.sent": ("mail", "SUCCESS", "סיכום נשלח במייל", ""),
    "mail.failed": ("mail", "ERROR", "שליחת המייל נכשלה",
                    "שירות המייל החזיר שגיאה. ב-Gmail: בדרך כלל סיסמת האפליקציה בוטלה או שגוגל חסם התחברות חשודה. ב-Azure: בדקו את MAIL_CONNECTION_STRING. סוג השגיאה בפרטים."),
    "ratelimit.limited": ("ratelimit", "SECURITY", "יותר מדי בקשות: נחסם (429)",
                          "משתמש או כתובת IP עברו את מגבלת הקצב של הפעולה. הבקשה נעצרה לפני שעלתה כסף (0 טוקנים), "
                          "והתשובה כללה Retry-After. בפרטים: איזו מדיניות, כמה לחכות, ו-suppressed_since_last: "
                          "כמה חסימות נוספות של אותו משתמש לא נרשמו (נרשמת שורה אחת לכל 10 שניות, כדי שהצפה לא תציף גם את הלוגים)."),
    "ratelimit.closed": ("ratelimit", "ERROR", "Redis לא זמין: פעולה יקרה נחסמה (503)",
                         "RATE_LIMIT_FAIL_MODE=closed, ו-Redis לא ענה. פעולות שעולות כסף נחסמות עד שהוא יחזור. "
                         "אם זה נמשך: בדקו את Redis, או העבירו ל-local."),
    "ratelimit.backend_down": ("ratelimit", "ERROR", "Redis לא עונה: מגביל הקצב עבר לגיבוי",
                               "החיבור ל-Redis נכשל (timeout של 200ms, סיסמה, רשת). ב-30 השניות הבאות לא פונים אליו בכלל "
                               "(circuit breaker), כדי שלא יאט כל בקשה. בינתיים כל מדיניות פועלת לפי ה-fail mode שלה: "
                               "local = מגביל בזיכרון של השרת, open = בלי הגבלה, closed = חסימה."),
    "ratelimit.backend_up": ("ratelimit", "SUCCESS", "Redis חזר לפעול", ""),
    "mail.limited": ("mail", "WARNING", "מגבלת שליחת מיילים",
                     "המשתמש שלח יותר מדי מיילים בשעה האחרונה. המגבלה מונעת שימוש באתר לשליחת ספאם."),
    "mail.not_configured": ("mail", "WARNING", "שליחת מייל לא מוגדרת",
                            "אין חיבור לשירות מייל בשרת. הריצו deploy/setup-gmail.ps1 (או setup-email.ps1)."),
    "history.saved": ("history", "DEBUG", "שאלה נשמרה בשיחה", ""),
    "history.changed": ("history", "INFO", "שיחה עודכנה", ""),
    "history.failed": ("history", "ERROR", "שמירת השיחה נכשלה",
                       "התשובה הגיעה למשתמש, אבל לא נשמרה בהיסטוריה. בדרך כלל בעיה זמנית ב-DB."),
    "db.error": ("db", "ERROR", "בסיס הנתונים לא זמין",
                 "השרת לא הצליח להתחבר ל-PostgreSQL. ייתכן שהוא עצור (כדי לחסוך) או שה-firewall חוסם."),
    "python.log": ("system", "WARNING", "הודעה מ-Python", ""),
}

MAX_MEMORY = 2000
RETENTION_DAYS = 7
MAX_ROWS = 50000

request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")
user_tag: contextvars.ContextVar[str] = contextvars.ContextVar("user_tag", default="")

_memory: deque = deque(maxlen=MAX_MEMORY)
_queue: queue.Queue = queue.Queue(maxsize=10000)
_seq = 0
_lock = threading.Lock()
_writer: threading.Thread | None = None
_flush_lock = threading.Lock()   # the writer and a reader never flush at the same time
_has_items = threading.Event()
_db_ok = True


def tag_for(user_key: str) -> str:
    """A short, stable tag for a user: enough to follow one person's requests, without who they are."""
    return "u-" + hashlib.sha256(user_key.encode()).hexdigest()[:6] if user_key else ""


def _clean(value):
    if isinstance(value, str):
        return mask_pii(value[:500])[0]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value[:30]]
    return value


def event(code: str, message: str = "", *, level: str | None = None, duration_ms: float | None = None,
          status: int | None = None, details: dict | None = None) -> dict:
    global _seq
    category, default_level, title, hint = EVENTS.get(code, ("system", "INFO", code, ""))
    with _lock:
        _seq += 1
        seq = _seq
    rec = {
        "mem_id": seq,
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "level": level or default_level,
        "category": category,
        "code": code,
        "title": title,
        "message": _clean(message or ""),
        "hint": hint,
        "request_id": request_id.get(),
        "user": user_tag.get(),
        "duration_ms": round(duration_ms, 1) if duration_ms is not None else None,
        "status": status,
        "details": _clean(details or {}),
    }
    _memory.append(rec)
    try:
        _queue.put_nowait(rec)
        _has_items.set()
    except queue.Full:
        pass
    try:  # one JSON line per event in the App Service log stream
        print(json.dumps({k: v for k, v in rec.items() if k not in ("hint", "mem_id")}, ensure_ascii=False), file=sys.stdout, flush=True)
    except Exception:
        pass
    return rec


def exception_details(exc: BaseException) -> dict:
    """Type, message and the innermost frame of our own code, for a CRITICAL/ERROR event."""
    frames = traceback.extract_tb(exc.__traceback__)
    ours = [f for f in frames if "/app/" in f.filename.replace("\\", "/")] or frames
    where = ours[-1] if ours else None
    return {
        "type": type(exc).__name__,
        "error": str(exc)[:300],
        "where": f"{where.filename.replace(chr(92), '/').split('/app/')[-1]}:{where.lineno} in {where.name}" if where else "",
        "stack": [f"{f.filename.replace(chr(92), '/').split('/')[-1]}:{f.lineno} {f.name}" for f in frames[-6:]],
    }


# ---------------------------------------------------------------- storage
INSERT = """INSERT INTO app_logs (ts, level, category, code, message, request_id, user_tag, duration_ms, status, details)
VALUES (%(ts)s, %(level)s, %(category)s, %(code)s, %(message)s, %(request_id)s, %(user)s, %(duration_ms)s, %(status)s, %(details)s)"""


def _flush(batch: list[dict]) -> None:
    global _db_ok
    from psycopg.types.json import Jsonb

    from app import db
    try:
        with db.pool().connection() as conn:
            with conn.cursor() as cur:
                cur.executemany(INSERT, [{**r, "details": Jsonb(r["details"])} for r in batch])
        _db_ok = True
    except Exception:
        _db_ok = False  # the in-memory ring still has them


def _drain_and_flush() -> None:
    """Events stay in the queue until they are written, so a reader that flushes first never misses one."""
    with _flush_lock:
        batch = []
        while True:
            try:
                batch.append(_queue.get_nowait())
            except queue.Empty:
                break
        if batch:
            _flush(batch)


def _write_loop() -> None:
    last_cleanup = 0.0
    while True:
        _has_items.wait()
        time.sleep(1.5)  # gather what arrives together: one round trip to the DB
        _has_items.clear()
        _drain_and_flush()
        if time.time() - last_cleanup > 600:
            last_cleanup = time.time()
            _cleanup()


def _cleanup() -> None:
    from app import db
    try:
        with db.pool().connection() as conn:
            conn.execute(f"DELETE FROM app_logs WHERE ts < now() - interval '{RETENTION_DAYS} days'")
            conn.execute("DELETE FROM app_logs WHERE id <= (SELECT max(id) FROM app_logs) - %s", (MAX_ROWS,))
    except Exception:
        pass


def start_writer() -> None:
    global _writer
    if _writer is None:
        _writer = threading.Thread(target=_write_loop, name="log-writer", daemon=True)
        _writer.start()


def flush_now() -> None:
    """Write whatever is queued (tests, and before reading the logs)."""
    _drain_and_flush()


# ---------------------------------------------------------------- reading
def _row(r) -> dict:
    code = r[4]
    category, _, title, hint = EVENTS.get(code, (r[3], r[2], code, ""))
    return {"id": r[0], "ts": r[1].isoformat(timespec="milliseconds"), "level": r[2], "category": r[3], "code": code,
            "title": title, "hint": hint, "message": r[5], "request_id": r[6], "user": r[7],
            "duration_ms": r[8], "status": r[9], "details": r[10]}


def query(min_level: str = "INFO", category: str | None = None, text: str | None = None,
          req_id: str | None = None, limit: int = 300) -> dict:
    """Newest first. Falls back to the in-memory ring when the DB is not reachable."""
    levels = [lv for lv in LEVELS if RANK[lv] >= RANK.get(min_level, 1)]
    if req_id:
        levels = LEVELS  # the full story of one request
    from app import db
    try:
        flush_now()
        where, params = ["level = ANY(%(levels)s)"], {"levels": levels, "limit": limit}
        if category:
            where.append("category = %(category)s")
            params["category"] = category
        if req_id:
            where.append("request_id = %(rid)s")
            params["rid"] = req_id
        if text:
            where.append("(message ILIKE %(q)s OR code ILIKE %(q)s OR details::text ILIKE %(q)s)")
            params["q"] = f"%{text}%"
        with db.pool().connection() as conn:
            rows = conn.execute(
                f"""SELECT id, ts, level, category, code, message, request_id, user_tag, duration_ms, status, details
                    FROM app_logs WHERE {' AND '.join(where)} ORDER BY ts DESC, id DESC LIMIT %(limit)s""", params).fetchall()
            stats = conn.execute(
                """SELECT count(*) FILTER (WHERE code IN ('http.request','http.client_error','http.validation','http.unhandled')),
                          count(*) FILTER (WHERE level = 'WARNING'), count(*) FILTER (WHERE level = 'SECURITY'),
                          count(*) FILTER (WHERE level IN ('ERROR','CRITICAL')),
                          avg(duration_ms) FILTER (WHERE category = 'http'),
                          percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms) FILTER (WHERE category = 'http')
                   FROM app_logs WHERE ts > now() - interval '24 hours'""").fetchone()
        return {"source": "db", "logs": [_row(r) for r in rows],
                "stats": {"requests": stats[0], "warnings": stats[1], "security": stats[2], "errors": stats[3],
                          "avg_ms": round(stats[4] or 0, 1), "p95_ms": round(stats[5] or 0, 1)}}
    except Exception as e:
        logs = [r for r in sorted(_memory, key=lambda r: r["ts"], reverse=True) if (r["level"] in levels)
                and (not category or r["category"] == category) and (not req_id or r["request_id"] == req_id)
                and (not text or text.lower() in json.dumps(r, ensure_ascii=False).lower())][:limit]
        return {"source": "memory", "db_error": type(e).__name__,
                "logs": [{**r, "id": r["mem_id"]} for r in logs], "stats": None}


def legend() -> dict:
    return {"levels": [{"level": lv, "text": LEVEL_INFO[lv]} for lv in LEVELS],
            "categories": [{"category": c, "text": t} for c, t in CATEGORY_INFO.items()]}


# ---------------------------------------------------------------- Python's own logging
class ToLogbook(logging.Handler):
    """Warnings and errors from any Python logger (our code, uvicorn, psycopg) become events too."""

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith("nadlan.logbook"):
            return
        details = {"logger": record.name, "where": f"{record.module}:{record.lineno}"}
        if record.exc_info and record.exc_info[1]:
            details.update(exception_details(record.exc_info[1]))
        level = "ERROR" if record.levelno >= logging.ERROR else "WARNING"
        event("python.log", record.getMessage(), level=level, details=details)


def install_handler() -> None:
    root = logging.getLogger()
    if not any(isinstance(h, ToLogbook) for h in root.handlers):
        h = ToLogbook(level=logging.WARNING)
        root.addHandler(h)
        if root.level > logging.WARNING or root.level == logging.NOTSET:
            root.setLevel(logging.WARNING)
