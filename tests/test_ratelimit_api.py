"""The HTTP contract of the rate limiter, through the real app: 429 + Retry-After + RateLimit-* headers,
a Hebrew message, the limit counted per user, and no model call once refused."""
import pytest
from fastapi.testclient import TestClient

from app import ratelimit
from tests.conftest import requires_db

pytestmark = [pytest.mark.integration, requires_db]


@pytest.fixture(scope="module")
def client():
    from app.main import app

    with TestClient(app) as c:
        yield c


def limited(**overrides):
    return ratelimit.use(ratelimit.Limiter(policies=ratelimit.with_limits(**overrides)))


def test_success_carries_ratelimit_headers(client):
    r = client.get("/api/config")
    assert r.status_code == 200
    assert r.headers["RateLimit-Limit"] == "120" and "Retry-After" not in r.headers
    assert int(r.headers["RateLimit-Remaining"]) < 120
    assert r.json()["rate_limits"]["backend"] == "memory"


def test_chat_429_with_retry_after_and_no_model_call(client, monkeypatch):
    limited(chat_minute=(2, 60))
    calls = []
    import app.main as main

    real = main.run_chat
    monkeypatch.setattr(main, "run_chat", lambda *a, **kw: calls.append(1) or real(*a, **kw))
    for _ in range(2):
        r = client.post("/api/chat", json={"question": "מה שכר הדירה?"})
        assert r.status_code == 200
    assert r.headers["RateLimit-Limit"] == "2" and r.headers["RateLimit-Remaining"] == "0"
    r = client.post("/api/chat", json={"question": "מה שכר הדירה?"})
    assert r.status_code == 429
    assert 1 <= int(r.headers["Retry-After"]) <= 60
    body = r.json()
    assert body["policy"] == "chat_minute" and body["retry_after"] == int(r.headers["Retry-After"])
    assert "נסו שוב בעוד" in body["detail"]
    assert len(calls) == 2  # the third question never reached the agent


def test_limits_are_per_user(client, monkeypatch):
    import app.main as main
    from dataclasses import replace

    monkeypatch.setattr(main, "settings", replace(main.settings, require_auth=True))
    limited(light=(1, 60))
    a = {"X-MS-CLIENT-PRINCIPAL-ID": "user-a", "X-MS-CLIENT-PRINCIPAL-NAME": "a@example.test"}
    b = {"X-MS-CLIENT-PRINCIPAL-ID": "user-b", "X-MS-CLIENT-PRINCIPAL-NAME": "b@example.test"}
    body = {"query": "שכר דירה", "modes": ["keyword"]}
    assert client.post("/api/search", json=body, headers=a).status_code == 200
    assert client.post("/api/search", json=body, headers=a).status_code == 429
    assert client.post("/api/search", json=body, headers=b).status_code == 200  # someone else is not affected


def test_global_limit_refuses_before_the_route(client):
    limited(**{"global": (3, 60)})
    codes = [client.get("/api/documents").status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    assert client.get("/api/health").status_code == 200  # /api/health has its own per-IP limit


def test_health_is_limited_per_ip(client):
    limited(public=(2, 60))
    codes = [client.get("/api/health").status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_static_page_is_not_limited(client):
    limited(**{"global": (1, 60), "public": (1, 60)})
    assert all(client.get("/").status_code == 200 for _ in range(5))


def test_closed_mode_returns_503(client, monkeypatch):
    from tests.test_ratelimit import BrokenRedis

    monkeypatch.setattr(ratelimit.logbook, "event", lambda *a, **kw: None)
    pols = ratelimit.default_policies("closed")
    ratelimit.use(ratelimit.Limiter(policies=pols, redis_backend=ratelimit.RedisBackend("", client=BrokenRedis())))
    r = client.post("/api/search", json={"query": "x", "modes": ["keyword"]})
    assert r.status_code == 503 and r.headers["Retry-After"] == "5"
    assert client.get("/api/documents").status_code == 200  # the cheap global limit fails open
