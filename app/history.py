"""Chat history: sessions of questions and answers, kept per user, plus an e-mail-ready summary."""
import json
import logging
import re
import uuid

from psycopg.types.json import Jsonb

from app import db, llm
from app.config import settings
from app.tokens import chat_cost

log = logging.getLogger("nadlan")

MAX_SESSIONS_PER_USER = 100   # the oldest sessions are deleted beyond this
MAX_TURNS_PER_SESSION = 100
TITLE_MAX = 80


def _new_id() -> str:
    return uuid.uuid4().hex[:16]


def _stored(response: dict) -> dict:
    """What a turn keeps: the answer and the trace, without the raw prompt messages (large, and include the system prompt)."""
    out = dict(response)
    out["trace"] = {k: v for k, v in (response.get("trace") or {}).items() if k != "messages"}
    return out


def save_turn(user_key: str, session_id: str | None, question: str, response: dict) -> dict:
    """Append a turn to the user's session, or start a new session. Returns the session."""
    with db.pool().connection() as conn:
        row = None
        if session_id:
            row = conn.execute("SELECT id FROM chat_sessions WHERE id = %s AND user_key = %s",
                               (session_id, user_key)).fetchone()
        if row:
            turns = conn.execute("SELECT count(*) FROM chat_turns WHERE session_id = %s", (session_id,)).fetchone()[0]
            if turns >= MAX_TURNS_PER_SESSION:
                row = None  # a full session: continue in a new one
        if not row:
            session_id = _new_id()
            conn.execute("INSERT INTO chat_sessions (id, user_key, first_question) VALUES (%s, %s, %s)",
                         (session_id, user_key, question))
            conn.execute(
                """DELETE FROM chat_sessions WHERE user_key = %s AND id NOT IN
                   (SELECT id FROM chat_sessions WHERE user_key = %s ORDER BY ended_at DESC LIMIT %s)""",
                (user_key, user_key, MAX_SESSIONS_PER_USER))
        conn.execute("INSERT INTO chat_turns (session_id, question, response) VALUES (%s, %s, %s)",
                     (session_id, question, Jsonb(_stored(response))))
        conn.execute("UPDATE chat_sessions SET ended_at = now() WHERE id = %s", (session_id,))
    return get_session(user_key, session_id)


SESSION_COLS = """s.id, s.title, s.first_question, s.started_at, s.ended_at,
       (SELECT count(*) FROM chat_turns t WHERE t.session_id = s.id) AS turns"""


def _session(row) -> dict:
    return {"id": row[0], "title": row[1], "first_question": row[2], "started_at": row[3].isoformat(),
            "ended_at": row[4].isoformat(), "turns": row[5]}


def list_sessions(user_key: str) -> list[dict]:
    with db.pool().connection() as conn:
        rows = conn.execute(f"SELECT {SESSION_COLS} FROM chat_sessions s WHERE s.user_key = %s ORDER BY s.ended_at DESC",
                            (user_key,)).fetchall()
    return [_session(r) for r in rows]


def get_session(user_key: str, session_id: str) -> dict | None:
    with db.pool().connection() as conn:
        row = conn.execute(f"SELECT {SESSION_COLS} FROM chat_sessions s WHERE s.id = %s AND s.user_key = %s",
                           (session_id, user_key)).fetchone()
    return _session(row) if row else None


def get_turns(user_key: str, session_id: str) -> list[dict] | None:
    if not get_session(user_key, session_id):
        return None
    with db.pool().connection() as conn:
        rows = conn.execute("SELECT question, response, created_at FROM chat_turns WHERE session_id = %s ORDER BY id",
                            (session_id,)).fetchall()
    return [{"question": q, "response": r, "created_at": t.isoformat()} for q, r, t in rows]


def rename(user_key: str, session_id: str, title: str | None) -> dict | None:
    title = re.sub(r"\s+", " ", title or "").strip()[:TITLE_MAX] or None  # empty = back to the first question
    with db.pool().connection() as conn:
        cur = conn.execute("UPDATE chat_sessions SET title = %s WHERE id = %s AND user_key = %s",
                           (title, session_id, user_key))
    return get_session(user_key, session_id) if cur.rowcount else None


def delete(user_key: str, session_id: str) -> bool:
    with db.pool().connection() as conn:
        cur = conn.execute("DELETE FROM chat_sessions WHERE id = %s AND user_key = %s", (session_id, user_key))
    return cur.rowcount > 0


# ---------------------------------------------------------------- summary for e-mail
SUMMARY_FORMAT = {
    "type": "json_schema",
    "json_schema": {"name": "summary", "strict": True, "schema": {
        "type": "object", "properties": {"points": {"type": "array", "items": {"type": "string"}}},
        "required": ["points"], "additionalProperties": False}},
}
SUMMARY_PROMPT = (
    "סכם את השיחה הבאה ב-2 עד 5 נקודות קצרות בעברית. השתמש רק במה שכתוב בתשובות: בלי להוסיף מידע, "
    "ובלי מספרים שלא מופיעים בהן. תשובה שהיא \"לא מצאתי\" מסוכמת כשאלה שלא נמצאה לה תשובה."
)


def _source(c: dict) -> str:
    if c["doc_id"] == "web":
        return c["section"]
    if c["doc_id"] == "cpi":
        return "מדד המחירים לצרכן, הלמ\"ס"
    if c["doc_id"] == "deals":
        return "טבלת עסקאות (נתונים לדוגמה)"
    return f"{c['doc_id']} §{c['section']}"


def summary(user_key: str, session_id: str) -> dict | None:
    session = get_session(user_key, session_id)
    turns = get_turns(user_key, session_id)
    if not session or not turns:
        return None
    usage, points = {"input": 0, "output": 0}, None
    if settings.provider != "mock":
        convo = "\n\n".join(f"שאלה: {t['question']}\nתשובה: {t['response'].get('answer', '')}" for t in turns)[:12000]
        try:
            resp = llm.chat([{"role": "system", "content": SUMMARY_PROMPT}, {"role": "user", "content": convo}],
                            None, SUMMARY_FORMAT, 0.2)
            points = json.loads(resp["content"] or "{}").get("points") or None
            usage = resp["usage"]
        except Exception:  # the summary is optional: fall back to the questions themselves
            log.exception("summary failed")
    if not points:  # mock, or the model failed: one line per question, from the answers as they are
        points = [f"{t['question']} – {(t['response'].get('answer') or '')[:160]}" for t in turns[:5]]
    name = session["title"] or session["first_question"]
    lines = [f"סיכום שיחה: {name}", f"{_when(session)}", "", "עיקרי הדברים:"]
    lines += [f"• {p}" for p in points]
    lines += ["", "השאלות והתשובות:"]
    for i, t in enumerate(turns, 1):
        r = t["response"]
        lines += [f"{i}. {t['question']}", f"   {r.get('answer', '')}"]
        comp = r.get("comparison")
        if comp:
            lines.append("   " + " | ".join(c["label"] for c in comp["columns"]))
            lines += [f"   {row['topic']}: " + " | ".join(row["values"]) for row in comp["rows"]]
        sources = list(dict.fromkeys(_source(c) for c in r.get("citations") or []))
        if sources:
            lines.append("   מקורות: " + "; ".join(sources))
    lines += ["", "נוצר ב-Nadlan Copilot. המסמכים באתר הם נתונים לדוגמה בלבד; מידע מהאינטרנט אינו נתון רשמי."]
    parts = [{"question": t["question"], "answer": t["response"].get("answer", ""),
              "comparison": t["response"].get("comparison"),
              "sources": list(dict.fromkeys(_source(c) for c in t["response"].get("citations") or []))} for t in turns]
    return {"subject": f"סיכום שיחה: {name}"[:120], "text": "\n".join(lines), "points": points,
            "name": name, "when": _when(session), "turns": parts,
            "tokens": usage, "cost_usd": chat_cost(usage["input"], usage["output"]) if usage["input"] else 0.0}


def _when(session: dict) -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Asia/Jerusalem")
    a = datetime.fromisoformat(session["started_at"]).astimezone(tz)
    b = datetime.fromisoformat(session["ended_at"]).astimezone(tz)
    end = b.strftime("%H:%M") if a.date() == b.date() else b.strftime("%d/%m/%Y %H:%M")
    return f"{a.strftime('%d/%m/%Y %H:%M')}–{end} ({session['turns']} שאלות)"
