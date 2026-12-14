import sys
from pathlib import Path

import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings  # noqa: E402

# Fictional files in every supported format, used as upload input by the tests.
SAMPLES_DIR = Path(__file__).resolve().parent.parent / "data" / "samples"


def _db_up() -> bool:
    try:
        with psycopg.connect(settings.database_url, connect_timeout=2):
            return True
    except Exception:
        return False


DB_AVAILABLE = _db_up()
requires_db = pytest.mark.skipif(not DB_AVAILABLE, reason="local Postgres not running (docker compose up -d)")


def pytest_configure(config):
    config.addinivalue_line("markers", "integration: needs the local Postgres DB")


def pytest_sessionfinish(session, exitstatus):
    from app import db

    db.close_pool()  # avoid "couldn't stop thread" warnings at exit


@pytest.fixture(autouse=True)
def fresh_rate_limiter():
    """Every test starts with empty counters (in memory, default limits), whatever REDIS_URL says."""
    from app import ratelimit

    ratelimit.use(ratelimit.Limiter(enabled=True))
    yield
