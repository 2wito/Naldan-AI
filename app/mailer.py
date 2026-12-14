"""Sends a chat summary by e-mail through Azure Communication Services (Email).

Configured by MAIL_CONNECTION_STRING and MAIL_SENDER (deploy/setup-email.ps1 sets both).
Limits keep the site from being used to send mail: per user per hour, and for the whole site per hour.
"""
import html
import re

from app import db
from app.config import settings

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
PER_USER_PER_HOUR = 5
SITE_PER_HOUR = 40
SEND_TIMEOUT_S = 60


class MailError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def configured() -> bool:
    return bool(settings.mail_connection_string and settings.mail_sender)


def masked(address: str) -> str:
    """For logs: the domain only (a***@gmail.com)."""
    name, _, domain = address.partition("@")
    return f"{name[:1]}***@{domain}"


def check_limits(user_key: str) -> None:
    with db.pool().connection() as conn:
        mine, site = conn.execute(
            """SELECT count(*) FILTER (WHERE user_key = %s), count(*)
               FROM mail_sends WHERE sent_at > now() - interval '1 hour'""", (user_key,)).fetchone()
    if mine >= PER_USER_PER_HOUR:
        raise MailError(f"אפשר לשלוח עד {PER_USER_PER_HOUR} מיילים בשעה. נסו שוב מאוחר יותר.", 429)
    if site >= SITE_PER_HOUR:
        raise MailError("הגענו למגבלת המיילים של האתר לשעה הקרובה. נסו שוב מאוחר יותר.", 429)


def record(user_key: str) -> None:
    with db.pool().connection() as conn:
        conn.execute("INSERT INTO mail_sends (user_key) VALUES (%s)", (user_key,))
        conn.execute("DELETE FROM mail_sends WHERE sent_at < now() - interval '2 days'")


def _client():  # replaced in tests
    from azure.communication.email import EmailClient

    return EmailClient.from_connection_string(settings.mail_connection_string)


def send(to: str, subject: str, text: str, html_body: str) -> str:
    """Returns the message id. Raises MailError with a Hebrew message."""
    if not configured():
        raise MailError("שליחת מיילים עוד לא מוגדרת בשרת.", 503)
    message = {
        "senderAddress": settings.mail_sender,
        "recipients": {"to": [{"address": to}]},
        "content": {"subject": subject, "plainText": text, "html": html_body},
    }
    try:
        poller = _client().begin_send(message)
        result = poller.result(timeout=SEND_TIMEOUT_S)
    except Exception as e:
        raise MailError(f"שירות המייל החזיר שגיאה ({type(e).__name__}).") from e
    if (result or {}).get("status") not in ("Succeeded", "succeeded"):
        raise MailError(f"שירות המייל לא אישר את השליחה (סטטוס: {(result or {}).get('status')}).")
    return str(result.get("id", ""))


def render_html(s: dict) -> str:
    """An RTL e-mail: title, time, summary points, then every question with its answer and sources."""
    e = html.escape
    points = "".join(f"<li style='margin:0 0 6px'>{e(p)}</li>" for p in s["points"])
    turns = "".join(
        f"""<div style="margin:0 0 16px;padding:12px 14px;background:#f5f5f7;border-radius:12px">
<div style="font-weight:600;color:#1d1d1f">{i}. {e(t['question'])}</div>
<div style="margin-top:6px;color:#1d1d1f;line-height:1.6">{e(t['answer'])}</div>
{f"<div style='margin-top:6px;font-size:12px;color:#6e6e73'>מקורות: {e('; '.join(t['sources']))}</div>" if t['sources'] else ''}
</div>""" for i, t in enumerate(s["turns"], 1))
    return f"""<!DOCTYPE html><html lang="he" dir="rtl"><body style="margin:0;background:#ffffff">
<div dir="rtl" style="max-width:640px;margin:0 auto;padding:24px 20px;font-family:-apple-system,'Segoe UI',Arial,sans-serif;color:#1d1d1f;text-align:right">
<div style="font-size:13px;color:#0071e3;font-weight:600">Nadlan Copilot</div>
<h1 style="font-size:22px;margin:6px 0 4px">{e(s['name'])}</h1>
<div style="font-size:13px;color:#6e6e73">{e(s['when'])}</div>
<h2 style="font-size:16px;margin:22px 0 8px">עיקרי הדברים</h2>
<ul style="padding-right:20px;margin:0;line-height:1.6">{points}</ul>
<h2 style="font-size:16px;margin:22px 0 10px">השאלות והתשובות</h2>
{turns}
<p style="font-size:12px;color:#6e6e73;margin-top:24px;border-top:1px solid #e5e5ea;padding-top:12px">
המסמכים באתר הם נתונים לדוגמה בלבד. מידע מהאינטרנט אינו נתון רשמי. המייל נשלח לבקשתך מתוך האתר.</p>
</div></body></html>"""
