"""CPI linkage: known-index rule, rebasing across CBS bases, errors. No network: a fake CBS API."""
import json
from datetime import date

import httpx
import pytest

from app import cpi


def _point(year, month, base, value, older=None):
    return {"year": year, "month": month, "currBase": {"baseDesc": base, "value": value},
            "prevBase": [{"baseDesc": b, "value": v, "coeff": 1.0} for b, v in (older or {}).items()]}


# 11/2024 is still on the "2022" base; from 01/2025 the CBS publishes on "2024" and gives the old base too.
POINTS = [
    _point(2024, 11, "2022 ממוצע", 108.7),
    _point(2024, 12, "2022 ממוצע", 108.4),
    _point(2025, 1, "2024 ממוצע", 101.5, {"2022 ממוצע": 109.31}),
    _point(2025, 11, "2024 ממוצע", 103.6, {"2022 ממוצע": 111.57}),
    _point(2025, 12, "2024 ממוצע", 103.9, {"2022 ממוצע": 111.89}),
    _point(2026, 9, "2024 ממוצע", 105.3, {"2022 ממוצע": 113.40}),
    _point(2026, 10, "2024 ממוצע", 105.2, {"2022 ממוצע": 113.29}),
]


@pytest.fixture
def fake_cbs(monkeypatch):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(dict(request.url.params))
        return httpx.Response(200, json={"month": [{"code": cpi.CPI_CODE, "date": list(reversed(POINTS))}]})

    monkeypatch.setattr(cpi, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    cpi._cache.update(at=0.0, points=None)
    yield calls
    cpi._cache.update(at=0.0, points=None)


def test_known_month_follows_publication_day():
    assert cpi.known_month(date(2026, 1, 1)) == (2025, 11)    # before the 15th: two months back
    assert cpi.known_month(date(2026, 1, 15)) == (2025, 12)   # from the 15th: last month's index
    assert cpi.known_month(date(2026, 2, 3)) == (2025, 12)


def test_same_base(fake_cbs):
    r = cpi.index_amount(7800, "2026-01-01", "2026-12-13")
    assert r["base_index"] == {"month": "11/2025", "value": 103.6, "base": "2024 ממוצע"}
    assert r["target_index"]["month"] == "10/2026"
    assert r["indexed_amount"] == round(7800 * 105.2 / 103.6, 2)
    assert r["change_pct"] == round((105.2 / 103.6 - 1) * 100, 2)
    assert fake_cbs[0]["coef"] == "true" and fake_cbs[0]["id"] == str(cpi.CPI_CODE)


def test_rebased_series_compared_in_the_old_base(fake_cbs):
    # Base month 11/2024 is on the 2022 base; the target is read in that same base, not the new one.
    r = cpi.index_amount(1000, "2025-01-01", "2026-11-20")
    assert r["base_index"]["base"] == "2022 ממוצע"
    assert r["target_index"]["value"] == 113.29 and r["target_index"]["published_value"] == 105.2
    assert r["indexed_amount"] == round(1000 * 113.29 / 108.7, 2)


def test_future_target_uses_latest_published(fake_cbs):
    r = cpi.index_amount(100, "2026-01-01", "2027-06-01")
    assert r["target_index"]["month"] == "10/2026" and r["latest_available"] == "10/2026"


def test_cache_avoids_second_call(fake_cbs):
    cpi.index_amount(100, "2026-01-01")
    cpi.index_amount(200, "2026-01-01")
    assert len(fake_cbs) == 1


@pytest.mark.parametrize("amount,base,to,msg", [
    (0, "2026-01-01", None, "חיובי"),
    (100, "not a date", None, "תאריך לא תקין"),
    (100, "2026-05-01", "2026-01-01", "מוקדם"),
    (100, "1990-01-01", None, "2000"),
    (100, "2024-01-01", None, "אין עדיין מדד"),   # 11/2023 is not in the fake series
])
def test_bad_input(fake_cbs, amount, base, to, msg):
    with pytest.raises(cpi.CpiError, match=msg):
        cpi.index_amount(amount, base, to)


def test_api_down_is_a_clear_error(monkeypatch):
    def handler(request):
        return httpx.Response(503, text="down")
    monkeypatch.setattr(cpi, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    cpi._cache.update(at=0.0, points=None)
    with pytest.raises(cpi.CpiError, match="503"):
        cpi.index_amount(100, "2026-01-01")


def test_result_is_json_serializable(fake_cbs):
    json.dumps(cpi.index_amount(7800, "2026-01-01"), ensure_ascii=False)


# --- grounding: the agent may only link values it read in the documents --------------------
LEASE_TEXT = ['דמי השכירות החודשיים הם 7,800 ש"ח.', "תקופת השכירות היא 12 חודשים, החל מ-1 בינואר 2026."]


@pytest.mark.parametrize("amount,base,missing", [
    (7800, "2026-01-01", []),
    (7800.0, "2026-01-01", []),
    (7800, "2023-01-01", ["התאריך 2023-01-01"]),   # a date the model filled in itself
    (7200, "2026-01-01", ["הסכום 7200"]),           # the rent of another lease
    (780, "2026-01-01", ["הסכום 780"]),             # a prefix of a real number is not a match
])
def test_grounding(amount, base, missing):
    from app.agent import _grounded
    assert _grounded(amount, base, LEASE_TEXT) == missing


def test_grounding_date_formats():
    from app.agent import _grounded
    assert _grounded(2850, "2026-03-01", ["monthly rent of $2,850.00", "begins on March 1, 2026"]) == []
    assert _grounded(7450, "2027-08-01", ['שכר הדירה 7,450 ש"ח', "מיום 01/08/2027"]) == []
    assert _grounded(7450, "2027-08-01", ['שכר הדירה 7,450 ש"ח', "מיום 1.8.2027"]) == []


def test_index_tool_refuses_ungrounded_values_without_calling_cbs(monkeypatch):
    from app.agent import tool_index_amount

    def boom():
        raise AssertionError("CBS must not be called for ungrounded values")
    monkeypatch.setattr(cpi, "_client", boom)
    ctx = {"evidence": LEASE_TEXT, "used_cpi": False}
    out, detail = tool_index_amount({"amount": 7800, "base_date": "2023-01-01", "to_date": None}, ctx)
    assert detail["grounding"] == {"ok": False, "missing": ["התאריך 2023-01-01"]}
    assert "search_documents" in json.loads(out)["error"] and ctx["used_cpi"] is False
