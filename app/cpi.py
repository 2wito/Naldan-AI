"""Consumer Price Index linkage (הצמדה למדד) with live data from the Central Bureau of Statistics.

Source: the CBS public index API (no key), series 120010 "מדד המחירים לצרכן - כללי".
https://www.cbs.gov.il/en/Pages/Api-Indices.aspx

Linking rule used here (the common one in Israeli leases):
- The CPI for month M is published around the 15th of month M+1.
- "The known index" on a date is the last index published by that date.
- Linked amount = amount * (target index / base index), both read in the same base:
  the API returns every point in older bases too (coef=true), so a 2023 contract and a
  2026 index can be compared even though the CBS rebased to "2024 average" in between.
Real contracts can add rules (a floor, a different base month). The tool says which rule it used.
"""
import time
from dataclasses import dataclass
from datetime import date

import httpx

API_URL = "https://api.cbs.gov.il/index/data/price"
SOURCE_URL = "https://www.cbs.gov.il/en/Pages/Api-Indices.aspx"
CPI_CODE = 120010
CPI_NAME = "מדד המחירים לצרכן - כללי"
# Sale contracts from a developer are usually linked to the residential construction inputs index.
INDICES = {
    "cpi": (CPI_CODE, CPI_NAME),
    "construction": (200010, "מדד מחירי תשומה בבנייה למגורים - כללי"),
}
PUBLISH_DAY = 15
CACHE_SECONDS = 6 * 3600
EARLIEST_YEAR = 2000


class CpiError(Exception):
    """Shown to the user (Hebrew)."""


@dataclass
class Point:
    year: int
    month: int
    base: str           # e.g. "2024 ממוצע"
    value: float        # value in that base
    older: dict         # base description -> value of the same month in an older base

    @property
    def label(self) -> str:
        return f"{self.month:02d}/{self.year}"

    def in_base(self, base: str) -> float | None:
        return self.value if base == self.base else self.older.get(base)


_caches: dict = {code: {"at": 0.0, "points": None} for code, _ in INDICES.values()}
_cache = _caches[CPI_CODE]  # the CPI cache (tests reset it)


def _client() -> httpx.Client:  # replaced in tests
    return httpx.Client(timeout=20)


def known_month(day: date) -> tuple[int, int]:
    """(year, month) of the last CPI published by this date."""
    back = 1 if day.day >= PUBLISH_DAY else 2
    y, m = day.year, day.month - back
    while m < 1:
        y, m = y - 1, m + 12
    return y, m


def fetch_points(start_year: int, code: int = CPI_CODE) -> list[Point]:
    """All monthly points from January of start_year, oldest first, cached for a few hours."""
    cache = _caches[code]
    cached = cache["points"]
    if cached and time.time() - cache["at"] < CACHE_SECONDS and cached[0].year <= start_year:
        return cached
    params = {"id": code, "format": "json", "download": "false", "coef": "true",
              "startPeriod": f"01-{max(start_year, EARLIEST_YEAR)}", "PageSize": 1000}
    try:
        with _client() as c:
            r = c.get(API_URL, params=params)
    except httpx.HTTPError as e:
        raise CpiError(f"לא הצלחתי להתחבר ל-API של הלמ\"ס ({type(e).__name__}).") from e
    if r.status_code != 200:
        raise CpiError(f"ה-API של הלמ\"ס החזיר שגיאה {r.status_code}.")
    try:
        rows = r.json()["month"][0]["date"]
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise CpiError("תשובה לא צפויה מה-API של הלמ\"ס.") from e
    points = []
    for x in rows:
        cur = x.get("currBase") or {}
        if cur.get("value") is None:
            continue
        older = {p["baseDesc"]: p["value"] for p in (x.get("prevBase") or []) if p.get("value") is not None}
        points.append(Point(int(x["year"]), int(x["month"]), cur["baseDesc"], float(cur["value"]), older))
    if not points:
        raise CpiError("ה-API של הלמ\"ס לא החזיר נתוני מדד.")
    points.sort(key=lambda p: (p.year, p.month))
    cache.update(at=time.time(), points=points)
    return points


def parse_date(text: str) -> date:
    try:
        return date.fromisoformat(text.strip()[:10])
    except (ValueError, AttributeError) as e:
        raise CpiError(f"תאריך לא תקין: {text!r}. צריך YYYY-MM-DD.") from e


def index_amount(amount: float, base_date: str, to_date: str | None = None, index: str = "cpi",
                 linked_pct: float = 100) -> dict:
    """Link an amount to an index ("cpi" or "construction") from base_date to to_date (default: today)."""
    if index not in INDICES:
        raise CpiError("מדד לא מוכר. אפשר להצמיד למדד המחירים לצרכן או למדד תשומות הבנייה למגורים.")
    code, name = INDICES[index]
    if not isinstance(linked_pct, (int, float)) or not 0 < linked_pct <= 100:
        raise CpiError("החלק הצמוד חייב להיות אחוז בין 0 ל-100.")
    if not isinstance(amount, (int, float)) or amount <= 0:
        raise CpiError("הסכום להצמדה חייב להיות מספר חיובי.")
    base_day = parse_date(base_date)
    target_day = parse_date(to_date) if to_date else date.today()
    if target_day < base_day:
        raise CpiError("תאריך היעד מוקדם מתאריך הבסיס.")
    if base_day.year < EARLIEST_YEAR:
        raise CpiError(f"אפשר להצמיד רק מ-{EARLIEST_YEAR} ואילך.")

    points = fetch_points(known_month(base_day)[0], code)
    by_month = {(p.year, p.month): p for p in points}
    base = by_month.get(known_month(base_day))
    if not base:
        raise CpiError(f"אין עדיין מדד שפורסם לתאריך הבסיס {base_day.isoformat()}.")
    wanted = known_month(target_day)
    target = by_month.get(wanted) or points[-1]  # not published yet: use the latest one
    if (target.year, target.month) < (base.year, base.month):
        target = base
    target_value = target.in_base(base.base)
    if target_value is None:
        raise CpiError(f"לא נמצא מקדם קישור בין הבסיס \"{base.base}\" לבסיס \"{target.base}\".")

    ratio = target_value / base.value
    # Only the linked part moves with the index (a developer contract often links 40% of the price).
    differential = amount * linked_pct / 100 * (ratio - 1)
    return {
        "amount": amount,
        "linked_pct": linked_pct,
        "indexation_differential": round(differential, 2),
        "indexed_amount": round(amount + differential, 2),
        "change_pct": round((ratio - 1) * 100, 2),
        "base_date": base_day.isoformat(),
        "base_index": {"month": base.label, "value": base.value, "base": base.base},
        "target_date": target_day.isoformat(),
        "target_index": {"month": target.label, "value": round(target_value, 4), "base": base.base,
                         "published_value": target.value, "published_base": target.base},
        "latest_available": points[-1].label,
        "rule": ("מדד הבסיס הוא המדד הידוע בתאריך הבסיס, ומדד היעד הוא המדד הידוע בתאריך היעד "
                 f"(מדד של חודש מתפרסם בסביבות ה-{PUBLISH_DAY} בחודש שאחריו). שני המדדים באותו בסיס."),
        "index": index,
        "index_name": name,
        "source": f"הלמ\"ס, {name} (קוד {code}), נתון חי",
        "source_url": SOURCE_URL,
    }
