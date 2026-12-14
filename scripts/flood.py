"""Simulate a burst of requests against a LOCAL server and show how the rate limiter answers.

Usage:
  python scripts/flood.py                          # 60 GETs to /api/documents, 20 at a time
  python scripts/flood.py --path /api/tokens --method POST --n 40
  python scripts/flood.py --path /api/health --n 100 --spoof   # random X-Forwarded-For on every request

Local addresses only (localhost, 127.0.0.1, ::1): this is a test tool, not a load generator for live sites.
Start the server with --no-proxy-headers (as .claude/launch.json does): by default uvicorn trusts
X-Forwarded-For from 127.0.0.1, which would make --spoof work locally even though the app ignores it.
Prints how many requests got 200 / 429 / other, where the first 429 came, the RateLimit-* headers
and Retry-After it carried, and the latency of refused vs. served requests.
"""
import argparse
import random
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import httpx

LOCAL = {"localhost", "127.0.0.1", "::1"}
BODIES = {"/api/tokens": {"texts": ["שלום עולם"]}, "/api/search": {"query": "שכר דירה", "modes": ["keyword"]},
          "/api/chat": {"question": "מה זמן התגובה לקריאה דחופה?"}}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="http://localhost:8000")
    ap.add_argument("--path", default="/api/documents")
    ap.add_argument("--method", default="GET", choices=["GET", "POST"])
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--spoof", action="store_true", help="send a random X-Forwarded-For (should not help)")
    a = ap.parse_args()

    host = urlparse(a.base).hostname or ""
    if host not in LOCAL:
        print(f"refusing to flood {host!r}: local servers only")
        return 2
    n = min(a.n, 1000)
    client = httpx.Client(base_url=a.base, timeout=60, headers={"X-Client-Id": "flood-test-client-0001"})
    body = BODIES.get(a.path)

    def one(i):
        headers = {"X-Forwarded-For": f"{random.randint(1, 223)}.{random.randint(0, 255)}.0.{i % 250}"} if a.spoof else {}
        t = time.perf_counter()
        r = client.request(a.method, a.path, json=body if a.method == "POST" else None, headers=headers)
        return i, r, (time.perf_counter() - t) * 1000

    t0 = time.perf_counter()
    with ThreadPoolExecutor(min(a.concurrency, 50)) as pool:
        rows = sorted(pool.map(one, range(n)), key=lambda x: x[0])
    total = time.perf_counter() - t0

    codes = Counter(r.status_code for _, r, _ in rows)
    print(f"{n} x {a.method} {a.path} in {total:.2f}s, {a.concurrency} at a time" + (" (spoofed X-Forwarded-For)" if a.spoof else ""))
    print("status: " + ", ".join(f"{k}: {v}" for k, v in sorted(codes.items())))
    first = next(((i, r) for i, r, _ in rows if r.status_code == 429), None)
    ok = next((r for _, r, _ in rows if r.status_code == 200), None)
    if ok is not None:
        print("served headers:  " + ", ".join(f"{k}={ok.headers[k]}" for k in ("RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset", "RateLimit-Policy") if k in ok.headers))
    if first:
        i, r = first
        print(f"first 429 at request #{i + 1}: Retry-After={r.headers.get('Retry-After')}, policy={r.json().get('policy')}")
        print("message:", r.json().get("detail"))
    for label, code in (("served", 200), ("refused", 429)):
        ms = [m for _, r, m in rows if r.status_code == code]
        if ms:
            print(f"{label:8} median {statistics.median(ms):.1f} ms, max {max(ms):.1f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
