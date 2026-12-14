"""Rate limiting: sliding windows per user, per IP and for the whole site.

Why: every chat, upload and eval costs money (model, embeddings, OCR), and the free App Service plan
has a daily CPU quota. A loop of requests can burn both ("denial of wallet").

Two algorithms, both sliding windows:
- "log"     exact. A sorted set of request times per key (Redis ZSET + Lua, or a deque in memory).
            Memory grows with the limit, so it is used for the low, expensive limits (chat, uploads).
- "counter" approximate, O(1). Two fixed buckets: count(previous) * overlap + count(current).
            Used for the high, cheap limits (all of /api per user or per IP, the site-wide daily cap).

Backends:
- MemoryBackend  per process. Exact with one gunicorn worker (the F1 plan), and the fallback for Redis.
- RedisBackend   shared by every worker and instance. Enabled when REDIS_URL is set. The Lua scripts
                 run atomically and take the time from Redis itself (no clock skew between workers).

If Redis fails: a short timeout, then a circuit breaker skips Redis for 30 s. Each policy says what
to do meanwhile (RATE_LIMIT_FAIL_MODE for the costly ones): "local" falls back to the in-process
limiter, "open" lets the request through, "closed" refuses it with 503.

Environment (all optional):
  RATE_LIMIT_ENABLED=true            false turns every limit off
  REDIS_URL=                         e.g. redis://localhost:6380/0 or rediss://:KEY@HOST:6380/0
  RATE_LIMIT_FAIL_MODE=local         local | open | closed, for the costly policies
  RATE_LIMIT_<POLICY>=limit/seconds  override one policy, e.g. RATE_LIMIT_CHAT_MINUTE=20/60
"""
from __future__ import annotations

import hashlib
import math
import os
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, replace

from app import logbook

LUA_DIR = os.path.join(os.path.dirname(__file__), "lua")


@dataclass(frozen=True)
class Policy:
    name: str
    limit: int
    window_s: int
    algo: str  # "log" | "counter"
    scope: str  # "client": the user or IP | "site": everyone together
    fail_mode: str  # "local" | "open" | "closed" when Redis is down
    message: str  # Hebrew, shown to the user with the wait time


def _policy(name, limit, window_s, algo, scope, fail_mode, message) -> Policy:
    override = os.getenv("RATE_LIMIT_" + name.upper(), "").strip()
    if override:
        n, _, w = override.partition("/")
        limit, window_s = int(n), int(w or window_s)
    return Policy(name, limit, window_s, algo, scope, fail_mode, message)


def default_policies(cost_fail_mode: str = "local") -> dict[str, Policy]:
    f = cost_fail_mode
    rows = [
        # name           limit  window   algo       scope     on Redis error
        ("public", 60, 60, "counter", "client", "open", "יותר מדי בקשות לכתובת הזו."),
        ("global", 120, 60, "counter", "client", "open", "שלחתם יותר מדי בקשות לשרת."),
        ("chat_minute", 10, 60, "log", "client", f, "שאלתם יותר מ-10 שאלות בדקה."),
        ("chat_day", 150, 86400, "log", "client", f, "הגעתם למגבלה של 150 שאלות ביום."),
        ("chat_site_day", 2000, 86400, "counter", "site", f, "האתר הגיע למגבלת השאלות היומית."),
        ("ingest", 10, 3600, "log", "client", f, "אפשר לעבד עד 10 קבצים בשעה."),
        ("summary", 10, 3600, "log", "client", f, "אפשר ליצור עד 10 סיכומים בשעה."),
        ("evals", 3, 3600, "log", "client", f, "אפשר להריץ Evals עד 3 פעמים בשעה."),
        ("light", 30, 60, "log", "client", f, "יותר מדי חיפושים בדקה."),
    ]
    return {r[0]: _policy(*r) for r in rows}


@dataclass
class Decision:
    allowed: bool
    policy: str
    limit: int
    remaining: int
    reset_s: int  # seconds until the window has room again (0 = it already has)
    retry_after_s: int  # only when refused
    backend: str  # memory | redis | memory-fallback | open | closed
    window_s: int = 0

    @property
    def status(self) -> int:
        return 503 if self.backend == "closed" else 429


class BackendUnavailable(Exception):
    pass


def counter_estimate(limit: int, window_ms: int, prev: int, cur: int, elapsed_ms: int) -> tuple[float, int]:
    """Sliding window counter: the previous bucket counts for the part of it still inside the window.
    Returns (estimated requests in the last window, ms until the estimate drops below the limit)."""
    weight = (window_ms - elapsed_ms) / window_ms
    estimate = prev * weight + cur
    if estimate < limit:
        wait = 0
    elif cur >= limit or prev == 0:
        wait = window_ms - elapsed_ms  # only the next bucket helps
    else:  # solve prev * (window - elapsed - t) / window + cur < limit for t
        wait = max(1, math.ceil(window_ms - elapsed_ms - (limit - cur) * window_ms / prev))
    return estimate, wait


def counter_remaining(limit: int, estimate: float) -> int:
    """How many more requests fit. The estimate is fractional: at 59.3 of 60, one more still fits."""
    return max(0, math.ceil(limit - estimate)) if estimate < limit else 0


# ------------------------------------------------------------------ backends
class MemoryBackend:
    name = "memory"

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._logs: dict[str, deque] = {}
        self._buckets: dict[str, tuple[int, int, int]] = {}  # key -> (bucket index, prev, cur)

    def hit(self, p: Policy, key: str) -> Decision:
        now_ms = int(self.clock() * 1000)
        window_ms = p.window_s * 1000
        with self._lock:
            if p.algo == "log":
                q = self._logs.setdefault(key, deque())
                while q and q[0] <= now_ms - window_ms:
                    q.popleft()
                allowed = len(q) < p.limit
                if allowed:
                    q.append(now_ms)
                reset = (q[0] + window_ms - now_ms) if q else 0
                remaining = p.limit - len(q)
                wait = 0 if allowed else reset
            else:
                idx, elapsed = divmod(now_ms, window_ms)
                b, prev, cur = self._buckets.get(key, (idx, 0, 0))
                if b != idx:
                    prev, cur = (cur if b == idx - 1 else 0), 0
                estimate, wait = counter_estimate(p.limit, window_ms, prev, cur, elapsed)
                allowed = wait == 0
                if allowed:
                    cur += 1
                    estimate += 1
                self._buckets[key] = (idx, prev, cur)
                remaining = counter_remaining(p.limit, estimate)
                reset = window_ms - elapsed
        return Decision(allowed, p.name, p.limit, max(0, remaining), _sec(reset), _sec(wait), self.name, p.window_s)

    def clear(self) -> None:
        with self._lock:
            self._logs.clear()
            self._buckets.clear()


class RedisBackend:
    name = "redis"
    BREAKER_S = 30

    def __init__(self, url: str, timeout_s: float = 0.2, client=None):
        if client is None:
            import redis  # only needed when REDIS_URL is set
            from redis.backoff import NoBackoff
            from redis.retry import Retry

            # One immediate reconnect: after a Redis restart every pooled connection is dead, and without
            # it each one would cost a failed call and a 30 s breaker cycle before the limiter recovers.
            client = redis.Redis.from_url(url, socket_timeout=timeout_s, socket_connect_timeout=timeout_s,
                                          health_check_interval=30, retry=Retry(NoBackoff(), 1),
                                          retry_on_error=[redis.ConnectionError, redis.TimeoutError])
        self.client = client
        with open(os.path.join(LUA_DIR, "sliding_log.lua"), encoding="utf-8") as f:
            self._log = self.client.register_script(f.read())
        with open(os.path.join(LUA_DIR, "sliding_counter.lua"), encoding="utf-8") as f:
            self._counter = self.client.register_script(f.read())
        self._down_until = 0.0
        self._lock = threading.Lock()
        self.down = False

    def hit(self, p: Policy, key: str) -> Decision:
        if time.monotonic() < self._down_until:
            raise BackendUnavailable("circuit open")
        window_ms = p.window_s * 1000
        try:
            if p.algo == "log":
                allowed, count, reset = self._log(keys=[key], args=[p.limit, window_ms, uuid.uuid4().hex])
                remaining, wait = p.limit - int(count), (0 if allowed else int(reset))
            else:
                allowed, prev, cur, elapsed = self._counter(keys=[key], args=[p.limit, window_ms])
                estimate, wait = counter_estimate(p.limit, window_ms, int(prev), int(cur), int(elapsed))
                # the script already counted this request when it was allowed
                remaining, reset = counter_remaining(p.limit, estimate), window_ms - int(elapsed)
                wait = 0 if allowed else max(wait, 1)
        except Exception as e:  # connection refused, timeout, auth, script error
            self._trip(e)
            raise BackendUnavailable(type(e).__name__) from e
        self._recovered()
        return Decision(bool(allowed), p.name, p.limit, max(0, remaining), _sec(reset), _sec(wait), self.name, p.window_s)

    def _trip(self, e: Exception) -> None:
        try:  # drop every pooled connection: after the breaker, start from fresh ones
            self.client.connection_pool.disconnect()
        except Exception:
            pass
        with self._lock:
            self._down_until = time.monotonic() + self.BREAKER_S
            first = not self.down
            self.down = True
        if first:
            logbook.event("ratelimit.backend_down", type(e).__name__,
                          details={"error": str(e)[:200], "retry_in_s": self.BREAKER_S})

    def _recovered(self) -> None:
        if self.down:
            with self._lock:
                was, self.down = self.down, False
            if was:
                logbook.event("ratelimit.backend_up")

    def clear(self) -> None:
        for k in self.client.scan_iter("rl:*"):
            self.client.delete(k)


def _sec(ms: float) -> int:
    return max(0, math.ceil(ms / 1000))


# ------------------------------------------------------------------ the limiter
class Limiter:
    LOG_EVERY_S = 10  # a flood must not turn into a flood of log rows

    def __init__(self, enabled: bool = True, redis_url: str = "", fail_mode: str = "local",
                 policies: dict[str, Policy] | None = None, memory: MemoryBackend | None = None,
                 redis_backend: RedisBackend | None = None):
        self.enabled = enabled
        self.policies = policies or default_policies(fail_mode)
        self.memory = memory or MemoryBackend()
        self.redis = redis_backend or (RedisBackend(redis_url) if (enabled and redis_url) else None)
        self._logged: dict[tuple[str, str], list] = {}
        self._log_lock = threading.Lock()

    @property
    def backend(self) -> str:
        if not self.enabled:
            return "off"
        if self.redis:
            return "redis (down: in-process fallback)" if self.redis.down else "redis"
        return "memory"

    def check(self, policy_names, identity: str) -> tuple[Decision | None, Decision | None]:
        """Apply the policies in order and stop at the first refusal. A refused request has already been
        counted by the policies before it, so the shortest window comes first.
        Returns (refusal or None, the decision with the least room left, for the headers)."""
        if not self.enabled:
            return None, None
        tightest = None
        for name in policy_names:
            p = self.policies[name]
            d = self._hit(p, identity)
            if not d.allowed:
                self._log_refusal(d, identity)
                return d, d
            if tightest is None or d.remaining < tightest.remaining:
                tightest = d
        return None, tightest

    def _hit(self, p: Policy, identity: str) -> Decision:
        key = f"rl:{p.name}:site" if p.scope == "site" else f"rl:{p.name}:{_hash(identity)}"
        if not self.redis:
            return self.memory.hit(p, key)
        try:
            return self.redis.hit(p, key)
        except BackendUnavailable:
            if p.fail_mode == "open":
                return Decision(True, p.name, p.limit, p.limit, 0, 0, "open", p.window_s)
            if p.fail_mode == "closed":
                return Decision(False, p.name, p.limit, 0, 0, 5, "closed", p.window_s)
            d = self.memory.hit(p, key)
            d.backend = "memory-fallback"
            return d

    def _log_refusal(self, d: Decision, identity: str) -> None:
        k = (d.policy, identity)
        now = time.monotonic()
        with self._log_lock:
            last, suppressed = self._logged.get(k, (0.0, 0))
            if now - last < self.LOG_EVERY_S:
                self._logged[k] = (last, suppressed + 1)
                return
            self._logged[k] = (now, 0)
            if len(self._logged) > 5000:  # forget old entries
                self._logged = {kk: v for kk, v in self._logged.items() if now - v[0] < 60}
        logbook.event("ratelimit.closed" if d.backend == "closed" else "ratelimit.limited",
                      f"{d.policy}: {d.limit} / {_window_text(d.window_s)}", status=d.status,
                      details={"policy": d.policy, "limit": d.limit, "window_s": d.window_s,
                               "retry_after_s": d.retry_after_s, "backend": d.backend,
                               "identity": logbook.tag_for(identity), "suppressed_since_last": suppressed})

    def describe(self) -> dict:
        return {"enabled": self.enabled, "backend": self.backend,
                "policies": [{"name": p.name, "limit": p.limit, "window_s": p.window_s, "algorithm": p.algo,
                              "scope": p.scope, "on_redis_error": p.fail_mode} for p in self.policies.values()]}

    def reset(self) -> None:
        self.memory.clear()
        if self.redis:
            self.redis.clear()
        self._logged.clear()


def _hash(identity: str) -> str:
    return hashlib.sha256(identity.encode()).hexdigest()[:20]


def _window_text(s: int) -> str:
    return {60: "דקה", 3600: "שעה", 86400: "יום"}.get(s, f"{s} שניות")


# ------------------------------------------------------------------ HTTP helpers
def headers(d: Decision | None) -> dict[str, str]:
    """IETF draft "RateLimit" header fields (the widely used -Limit/-Remaining/-Reset form)."""
    if d is None:
        return {}
    h = {"RateLimit-Limit": str(d.limit), "RateLimit-Remaining": str(d.remaining),
         "RateLimit-Reset": str(d.reset_s), "RateLimit-Policy": f"{d.limit};w={d.window_s}"}
    if not d.allowed:
        h["Retry-After"] = str(max(1, d.retry_after_s))
    return h


def refusal_body(d: Decision, policy: Policy) -> dict:
    wait = max(1, d.retry_after_s)
    if d.backend == "closed":
        text = "שירות הגבלת הקצב לא זמין כרגע, ולכן הפעולה היקרה הזו חסומה זמנית. נסו שוב בעוד כמה שניות."
    else:
        text = f"{policy.message} נסו שוב בעוד {_wait_text(wait)}."
    return {"detail": text, "policy": d.policy, "retry_after": wait, "limit": d.limit, "window_s": d.window_s}


def _wait_text(s: int) -> str:
    if s < 90:
        return f"{s} שניות"
    if s < 5400:
        return f"{round(s / 60)} דקות"
    return f"{round(s / 3600)} שעות"


def client_ip(request, trust_proxy: bool) -> str:
    """The address that connected. Behind App Service the front end adds the caller to X-Forwarded-For
    ("ip:port"); a client can put anything before it, so only the last entry is trusted."""
    if trust_proxy:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            last = xff.split(",")[-1].strip()
            if last.startswith("["):  # [IPv6]:port
                return last[1:].split("]")[0]
            return last.rsplit(":", 1)[0] if last.count(":") == 1 else last
    return request.client.host if request.client else "unknown"


# ------------------------------------------------------------------ the process-wide limiter
_limiter: Limiter | None = None


def build_from_env() -> Limiter:
    enabled = os.getenv("RATE_LIMIT_ENABLED", "true").lower() != "false"
    mode = os.getenv("RATE_LIMIT_FAIL_MODE", "local").strip().lower()
    if mode not in ("local", "open", "closed"):
        mode = "local"
    return Limiter(enabled, os.getenv("REDIS_URL", "").strip(), mode)


def limiter() -> Limiter:
    global _limiter
    if _limiter is None:
        _limiter = build_from_env()
    return _limiter


def use(new: Limiter) -> Limiter:
    """Swap the limiter (tests)."""
    global _limiter
    _limiter = new
    return new


def with_limits(**overrides) -> dict[str, Policy]:
    """Default policies with some limits changed, e.g. with_limits(chat_minute=(2, 60))."""
    pols = default_policies()
    for name, (limit, window_s) in overrides.items():
        pols[name] = replace(pols[name], limit=limit, window_s=window_s)
    return pols
