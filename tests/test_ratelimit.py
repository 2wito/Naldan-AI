"""Rate limiting: the sliding-window algorithms, the HTTP contract (429, Retry-After, RateLimit-*),
the Redis backend against a real Redis, and what happens when Redis fails."""
import os
import threading
from types import SimpleNamespace

import pytest

from app import ratelimit
from app.ratelimit import Limiter, MemoryBackend, Policy, RedisBackend, counter_estimate

REDIS_TEST_URL = os.getenv("REDIS_TEST_URL", "redis://localhost:6380/15")


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def pol(limit, window_s, algo="log", scope="client", fail="local", name="p"):
    return Policy(name, limit, window_s, algo, scope, fail, "יותר מדי.")


# ------------------------------------------------------------------ algorithms (fake clock)
def test_sliding_log_refuses_then_slides():
    clock = Clock()
    m = MemoryBackend(clock)
    p = pol(3, 60)
    assert [m.hit(p, "k").allowed for _ in range(3)] == [True, True, True]
    d = m.hit(p, "k")
    assert not d.allowed and d.remaining == 0 and d.retry_after_s == 60
    clock.t += 59.5
    assert not m.hit(p, "k").allowed  # still inside the window: no fixed-window reset at a boundary
    clock.t += 0.6
    assert m.hit(p, "k").allowed  # the oldest request left the window


def test_sliding_log_waits_only_for_the_oldest_request():
    clock = Clock()
    m = MemoryBackend(clock)
    p = pol(3, 60)
    m.hit(p, "k")
    clock.t += 30
    m.hit(p, "k")
    m.hit(p, "k")
    d = m.hit(p, "k")
    assert not d.allowed and d.retry_after_s == 30  # the first request leaves at t=60
    clock.t += 30
    assert m.hit(p, "k").allowed
    assert not m.hit(p, "k").allowed  # the two from t=30 are still there


def test_keys_are_independent():
    m = MemoryBackend(Clock())
    p = pol(1, 60)
    assert m.hit(p, "a").allowed and m.hit(p, "b").allowed
    assert not m.hit(p, "a").allowed


def test_counter_estimate_math():
    assert counter_estimate(10, 60000, 0, 9, 1000) == (9, 0)
    est, wait = counter_estimate(10, 60000, 10, 0, 0)  # start of a bucket after a full one
    assert est == 10 and wait == 1  # 1 ms later the old bucket weighs a little less
    est, wait = counter_estimate(10, 60000, 10, 0, 30000)  # half of the previous bucket still counts
    assert est == 5 and wait == 0
    assert counter_estimate(10, 60000, 0, 10, 20000)[1] == 40000  # only the next bucket helps


def test_sliding_counter_weights_the_previous_bucket():
    clock = Clock(600.0)  # 600 s = the start of a 60 s bucket
    m = MemoryBackend(clock)
    p = pol(10, 60, algo="counter")
    assert all(m.hit(p, "k").allowed for _ in range(10))
    assert not m.hit(p, "k").allowed
    clock.t += 60  # next bucket: the previous one still counts in full
    d = m.hit(p, "k")
    assert not d.allowed and d.retry_after_s >= 1
    clock.t += 30  # half way: 10 * 0.5 = 5
    assert sum(m.hit(p, "k").allowed for _ in range(10)) == 5


def test_policy_override_from_env(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_CHAT_MINUTE", "2/30")
    p = ratelimit.default_policies()["chat_minute"]
    assert (p.limit, p.window_s) == (2, 30)


def test_check_stops_at_first_refusal_and_reports_the_tightest():
    lim = Limiter(policies={"a": pol(5, 60, name="a"), "b": pol(2, 60, name="b")})
    refusal, tight = lim.check(("a", "b"), "ip:1")
    assert refusal is None and tight.policy == "b" and tight.remaining == 1
    lim.check(("a", "b"), "ip:1")
    refusal, _ = lim.check(("a", "b"), "ip:1")
    assert refusal.policy == "b"


def test_disabled_limits_nothing():
    lim = Limiter(enabled=False)
    assert lim.check(("chat_minute",), "x") == (None, None)


def test_refusal_logged_once_per_10s(monkeypatch):
    events = []
    monkeypatch.setattr(ratelimit.logbook, "event", lambda code, *a, **kw: events.append((code, kw)))
    lim = Limiter(policies={"p": pol(1, 60)})
    for _ in range(20):
        lim.check(("p",), "ip:flood")
    assert [c for c, _ in events] == ["ratelimit.limited"]
    lim._logged[("p", "ip:flood")] = (0.0, 18)  # 10 s later
    lim.check(("p",), "ip:flood")
    assert events[-1][1]["details"]["suppressed_since_last"] == 18


# ------------------------------------------------------------------ headers and client IP
def test_headers():
    ok = ratelimit.Decision(True, "p", 10, 7, 42, 0, "memory", 60)
    h = ratelimit.headers(ok)
    assert h == {"RateLimit-Limit": "10", "RateLimit-Remaining": "7", "RateLimit-Reset": "42", "RateLimit-Policy": "10;w=60"}
    no = ratelimit.Decision(False, "p", 10, 0, 42, 42, "memory", 60)
    assert ratelimit.headers(no)["Retry-After"] == "42"
    assert ratelimit.headers(None) == {}


def req(xff=None, host="10.0.0.9"):
    return SimpleNamespace(headers={"x-forwarded-for": xff} if xff else {}, client=SimpleNamespace(host=host))


def test_client_ip():
    assert ratelimit.client_ip(req("1.2.3.4:5555"), trust_proxy=False) == "10.0.0.9"  # not behind the platform
    assert ratelimit.client_ip(req("1.2.3.4:5555"), trust_proxy=True) == "1.2.3.4"
    assert ratelimit.client_ip(req("6.6.6.6, 1.2.3.4:5555"), trust_proxy=True) == "1.2.3.4"  # spoofed entry ignored
    assert ratelimit.client_ip(req("[2001:db8::1]:443"), trust_proxy=True) == "2001:db8::1"
    assert ratelimit.client_ip(req("2001:db8::1"), trust_proxy=True) == "2001:db8::1"
    assert ratelimit.client_ip(req(None), trust_proxy=True) == "10.0.0.9"


# ------------------------------------------------------------------ Redis down: fallback and breaker
class BrokenRedis:
    def __init__(self):
        self.calls = 0

    def register_script(self, _):
        def run(*a, **kw):
            self.calls += 1
            raise ConnectionError("redis is down")
        return run


@pytest.mark.parametrize("mode, allowed_after_limit, backend", [
    ("local", False, "memory-fallback"),  # still limited, in this process
    ("open", True, "open"),
    ("closed", False, "closed"),
])
def test_redis_down_fail_modes(monkeypatch, mode, allowed_after_limit, backend):
    monkeypatch.setattr(ratelimit.logbook, "event", lambda *a, **kw: None)
    broken = BrokenRedis()
    lim = Limiter(policies={"p": pol(2, 60, fail=mode)}, redis_backend=RedisBackend("", client=broken))
    results = [lim.check(("p",), "u")[0] for _ in range(3)]
    last = results[-1]
    assert (last is None) == allowed_after_limit
    if mode == "closed":
        assert results[0].backend == "closed" and results[0].status == 503
    elif mode == "local":
        assert results[0] is None and last.backend == backend and last.status == 429


def test_breaker_skips_redis_and_logs_once(monkeypatch):
    events = []
    monkeypatch.setattr(ratelimit.logbook, "event", lambda code, *a, **kw: events.append(code))
    broken = BrokenRedis()
    backend = RedisBackend("", client=broken)
    lim = Limiter(policies={"p": pol(100, 60)}, redis_backend=backend)
    for _ in range(50):
        lim.check(("p",), "u")
    assert broken.calls == 1  # the breaker opened after the first failure
    assert events.count("ratelimit.backend_down") == 1
    assert "down" in lim.backend


# ------------------------------------------------------------------ real Redis
def _redis():
    try:
        import redis

        c = redis.Redis.from_url(REDIS_TEST_URL, socket_timeout=0.5, socket_connect_timeout=0.5)
        c.ping()
        return c
    except Exception:
        return None


needs_redis = pytest.mark.skipif(_redis() is None, reason="local Redis not running (docker compose up -d redis)")


@pytest.fixture
def rb():
    c = _redis()
    c.flushdb()
    yield RedisBackend(REDIS_TEST_URL, client=c)
    c.flushdb()


@needs_redis
def test_redis_sliding_log(rb):
    p = pol(3, 60)
    assert [rb.hit(p, "rl:t:a").allowed for _ in range(4)] == [True, True, True, False]
    d = rb.hit(p, "rl:t:a")
    assert d.remaining == 0 and 58 <= d.retry_after_s <= 60 and d.backend == "redis"
    assert rb.client.zcard("rl:t:a") == 3  # refused requests are not stored
    assert 0 < rb.client.pttl("rl:t:a") <= 60000  # keys expire on their own


@needs_redis
def test_redis_sliding_counter(rb):
    p = pol(5, 60, algo="counter")
    assert sum(rb.hit(p, "rl:t:c").allowed for _ in range(8)) == 5


@needs_redis
def test_redis_is_atomic_under_concurrency(rb):
    """50 threads at once against a limit of 20: exactly 20 get through (no read-then-write race)."""
    p = pol(20, 60)
    out = []
    lock = threading.Lock()

    def go():
        d = rb.hit(p, "rl:t:race")
        with lock:
            out.append(d.allowed)

    threads = [threading.Thread(target=go) for _ in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(out) == 20


@needs_redis
def test_redis_is_shared_between_workers(rb):
    """Two limiters = two gunicorn workers. In memory each would allow 3; with Redis, 3 in total."""
    pols = {"p": pol(3, 60)}
    w1 = Limiter(policies=pols, redis_backend=rb)
    w2 = Limiter(policies=pols, redis_backend=RedisBackend(REDIS_TEST_URL, client=rb.client))
    allowed = [w.check(("p",), "user:1")[0] is None for w in (w1, w2, w1, w2, w1, w2)]
    assert sum(allowed) == 3


@needs_redis
def test_redis_dies_midway_then_recovers(rb, monkeypatch):
    events = []
    monkeypatch.setattr(ratelimit.logbook, "event", lambda code, *a, **kw: events.append(code))
    lim = Limiter(policies={"p": pol(2, 60)}, redis_backend=rb)
    assert lim.check(("p",), "u")[0] is None  # via Redis
    good = rb._log
    rb._log = BrokenRedis().register_script("")  # Redis goes away
    d = lim.check(("p",), "u")
    assert d[0] is None and d[1].backend == "memory-fallback"
    rb._log, rb._down_until = good, 0.0  # back, and the breaker's 30 s have passed
    lim.check(("p",), "u")
    assert events == ["ratelimit.backend_down", "ratelimit.backend_up"]


@needs_redis
def test_redis_restart_costs_no_fallback(monkeypatch):
    """A Redis restart drops every connection. The next call reconnects at once, without the breaker."""
    import redis

    events = []
    monkeypatch.setattr(ratelimit.logbook, "event", lambda code, *a, **kw: events.append(code))
    backend = RedisBackend(REDIS_TEST_URL)  # the real client settings, retry included
    backend.client.flushdb()
    p = pol(100, 60)
    assert backend.hit(p, "rl:t:restart").allowed
    admin = redis.Redis.from_url(REDIS_TEST_URL)
    admin.client_kill_filter(_type="normal", skipme=True)  # what a restart does to our connections
    d = backend.hit(p, "rl:t:restart")
    assert d.allowed and d.backend == "redis" and events == []
    backend.client.flushdb()


def test_counter_remaining_counts_a_partial_slot():
    assert ratelimit.counter_remaining(60, 59.3) == 1  # 59.3 < 60: one more request is allowed
    assert ratelimit.counter_remaining(60, 59) == 1
    assert ratelimit.counter_remaining(60, 60) == 0
    assert ratelimit.counter_remaining(60, 12.5) == 48


def test_counter_remaining_matches_what_is_allowed():
    """Whatever RateLimit-Remaining says is exactly how many more requests get through."""
    clock = Clock(630.0)  # half way into a bucket
    m = MemoryBackend(clock)
    p = pol(10, 60, algo="counter")
    clock.t -= 60
    for _ in range(7):
        m.hit(p, "k")  # previous bucket: 7, weighs 3.5 now
    clock.t += 60
    d = m.hit(p, "k")
    assert d.allowed
    assert sum(m.hit(p, "k").allowed for _ in range(20)) == d.remaining
