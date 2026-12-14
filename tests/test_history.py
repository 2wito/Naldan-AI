"""Chat history per user: sessions, ownership, rename, delete, summary."""
import uuid

import pytest
from fastapi.testclient import TestClient

from tests.conftest import requires_db

pytestmark = [pytest.mark.integration, requires_db]


@pytest.fixture(scope="module")
def client():
    from app.config import settings

    if settings.provider != "mock":
        pytest.skip("history tests assume the mock provider")
    from app.main import app

    with TestClient(app) as c:
        yield c


def browser():
    return {"X-Client-Id": uuid.uuid4().hex}


def ask(client, headers, question, session_id=None):
    r = client.post("/api/chat", json={"question": question, "session_id": session_id}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_chat_is_saved_and_continued(client):
    me = browser()
    first = ask(client, me, "מה תקופת הבדק לרטיבות ואיטום?")
    s = first["session"]
    assert s["turns"] == 1 and s["first_question"] == "מה תקופת הבדק לרטיבות ואיטום?" and s["title"] is None
    second = ask(client, me, "תוך כמה זמן מגיע טכנאי לליקוי דחוף?", s["id"])
    assert second["session"]["id"] == s["id"] and second["session"]["turns"] == 2
    assert second["session"]["ended_at"] >= s["ended_at"]
    listed = client.get("/api/sessions", headers=me).json()["sessions"]
    assert [x["id"] for x in listed] == [s["id"]]
    got = client.get(f"/api/sessions/{s['id']}", headers=me).json()
    assert [t["question"] for t in got["turns"]] == ["מה תקופת הבדק לרטיבות ואיטום?", "תוך כמה זמן מגיע טכנאי לליקוי דחוף?"]
    assert got["turns"][0]["response"]["citations"][0]["doc_id"] == "procedure_warranty"
    assert "messages" not in got["turns"][0]["response"]["trace"]     # the raw prompt is not stored
    assert got["turns"][0]["response"]["trace"]["steps"]                # the trace is, for Under the Hood


def test_no_session_id_starts_a_new_chat(client):
    me = browser()
    a = ask(client, me, "תוך כמה זמן מגיע טכנאי לליקוי דחוף?")["session"]["id"]
    b = ask(client, me, "תוך כמה זמן מגיע טכנאי לליקוי דחוף?")["session"]["id"]
    assert a != b and len(client.get("/api/sessions", headers=me).json()["sessions"]) == 2


def test_other_users_cannot_see_or_touch_a_chat(client):
    me, other = browser(), browser()
    sid = ask(client, me, "תוך כמה זמן מגיע טכנאי לליקוי דחוף?")["session"]["id"]
    assert client.get("/api/sessions", headers=other).json()["sessions"] == []
    assert client.get(f"/api/sessions/{sid}", headers=other).status_code == 404
    assert client.patch(f"/api/sessions/{sid}", json={"title": "x"}, headers=other).status_code == 404
    assert client.delete(f"/api/sessions/{sid}", headers=other).status_code == 404
    assert client.post(f"/api/sessions/{sid}/summary", headers=other).status_code == 404
    # continuing someone else's session id starts a new chat of your own instead
    mine = ask(client, other, "תוך כמה זמן מגיע טכנאי לליקוי דחוף?", sid)["session"]["id"]
    assert mine != sid
    assert client.get(f"/api/sessions/{sid}", headers=me).json()["session"]["turns"] == 1


def test_rename_and_delete(client):
    me = browser()
    sid = ask(client, me, "תוך כמה זמן מגיע טכנאי לליקוי דחוף?")["session"]["id"]
    r = client.patch(f"/api/sessions/{sid}", json={"title": "  נוהל   חירום  "}, headers=me)
    assert r.status_code == 200 and r.json()["title"] == "נוהל חירום"
    assert client.patch(f"/api/sessions/{sid}", json={"title": ""}, headers=me).json()["title"] is None
    assert client.delete(f"/api/sessions/{sid}", headers=me).status_code == 200
    assert client.get(f"/api/sessions/{sid}", headers=me).status_code == 404


def test_summary_for_email(client):
    me = browser()
    sid = ask(client, me, "מה תקופת הבדק לרטיבות ואיטום?")["session"]["id"]
    ask(client, me, "מה גובה הארנונה בבת ים?", sid)
    s = client.post(f"/api/sessions/{sid}/summary", headers=me).json()
    assert s["subject"].startswith("סיכום שיחה: מה תקופת הבדק")
    assert "1. מה תקופת הבדק לרטיבות ואיטום?" in s["text"] and "2. מה גובה הארנונה בבת ים?" in s["text"]
    assert "procedure_warranty §" in s["text"] and "הדגמה בלבד" in s["text"]


def test_no_browser_id_still_answers_but_keeps_no_history(client):
    r = client.post("/api/chat", json={"question": "תוך כמה זמן מגיע טכנאי לליקוי דחוף?"})
    assert r.status_code == 200 and r.json()["session"] is None
    assert client.get("/api/sessions").status_code == 400


def test_signed_in_user_owns_the_history(monkeypatch, client):
    from app import main

    me = browser()
    spoof = {**me, "X-MS-CLIENT-PRINCIPAL-ID": "victim-id"}
    sid = ask(client, spoof, "תוך כמה זמן מגיע טכנאי לליקוי דחוף?")["session"]["id"]
    # without Easy Auth the header is ignored: the chat belongs to the browser id, not to "victim-id"
    assert sid in [x["id"] for x in client.get("/api/sessions", headers=me).json()["sessions"]]
    monkeypatch.setattr(main.settings.__class__, "require_auth", property(lambda self: True))
    user = {"X-MS-CLIENT-PRINCIPAL-ID": "u-" + uuid.uuid4().hex, "X-MS-CLIENT-PRINCIPAL-NAME": "demo@example.com"}
    sid2 = ask(client, user, "תוך כמה זמן מגיע טכנאי לליקוי דחוף?")["session"]["id"]
    # the same person from another browser (no client id) sees the same history
    assert [x["id"] for x in client.get("/api/sessions", headers=user).json()["sessions"]] == [sid2]
    assert client.get("/api/sessions", headers=user).json()["user"] == "demo@example.com"


def test_frontend_files_are_revalidated(client):
    for path in ("/", "/app.js", "/style.css"):
        assert client.get(path).headers["cache-control"] == "no-cache"
