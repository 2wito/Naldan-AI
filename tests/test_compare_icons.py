"""Integration: several documents in one chat (compare), and folder emoji."""
import uuid

import pytest
from fastapi.testclient import TestClient

from tests.conftest import requires_db

pytestmark = [pytest.mark.integration, requires_db]


@pytest.fixture(scope="module")
def client():
    from app.config import settings

    if settings.provider != "mock":
        pytest.skip("assumes the mock provider")
    from app.main import app

    with TestClient(app) as c:
        yield c


def _search_steps(res):
    return [s for s in res["trace"]["steps"] if s.get("type") == "tool" and s.get("name") == "search_documents"]


def test_two_documents_are_searched_one_by_one(client):
    ids = ["sale_ganei_haprahim", "lease_alon_hayam_tower"]
    res = client.post("/api/chat", json={"question": "תשווה בין החוזים: מחיר, דמי שכירות וערבות", "collection": "demo",
                                         "doc_ids": ids}).json()
    assert res["trace"]["scope"]["doc_ids"] == ids
    steps = _search_steps(res)
    assert steps, res["trace"]["steps"]
    got = {r["doc_id"] for r in steps[0]["results"]}
    assert got == set(ids)  # both documents reach the model, not only the longer one
    assert steps[0]["scope"]["per_document_k"] >= 2
    assert all(c["doc_id"] in ids for c in res["citations"])


def test_comparison_comes_back_as_a_table_with_titles(client):
    ids = ["sale_ganei_haprahim", "lease_alon_hayam_tower"]
    res = client.post("/api/chat", json={"question": "תשווה בין החוזים", "collection": "demo", "doc_ids": ids}).json()
    comp = res["comparison"]
    assert [c["doc_id"] for c in comp["columns"]] == ids
    assert all(len(r["values"]) == 2 for r in comp["rows"])
    assert set(res["doc_titles"]) >= set(ids)  # the UI shows titles, not ids
    assert "sale_ganei" not in res["answer"] and "lease_alon" not in res["answer"]
    # Titles with quotes in them ('פרויקט "גני הפרחים", רעננה') keep their full name as the column label.
    assert [c["label"] for c in comp["columns"]] == [res["doc_titles"][i] for i in ids]


def test_comparison_table_is_checked():
    from app.agent import _check_comparison

    ctx = {"doc_ids": ["a", "b"]}
    ans = {"found_in_sources": True, "comparison": {
        "columns": [{"doc_id": "a", "label": "א"}, {"doc_id": "x", "label": "made up"}, {"doc_id": "b", "label": "ב"}],
        "rows": [{"topic": "מחיר", "values": ["1", "2", ""]}, {"topic": "", "values": ["z"]}]}}
    _check_comparison(ans, ctx)
    assert [c["doc_id"] for c in ans["comparison"]["columns"]] == ["a", "b"]  # a column for a document not picked is dropped
    assert ans["comparison"]["rows"] == [{"topic": "מחיר", "values": ["1", "לא מצוין"]}]
    ans = {"found_in_sources": True, "comparison": {"columns": [{"doc_id": "a", "label": "א"}], "rows": []}}
    _check_comparison(ans, {"doc_ids": ["a"]})
    assert ans["comparison"] is None  # one document is not a comparison
    ans = {"found_in_sources": False, "comparison": {"columns": [{"doc_id": "a", "label": "א"}, {"doc_id": "b", "label": "ב"}], "rows": []}}
    _check_comparison(ans, ctx)
    assert ans["comparison"] is None  # no sources, no table


def test_one_document_in_the_list_is_the_single_scope(client):
    res = client.post("/api/chat", json={"question": "מה הפיקדון?", "doc_ids": ["lease_ahuza_120"]}).json()
    assert res["trace"]["scope"]["doc_id"] == "lease_ahuza_120" and not res["trace"]["scope"]["doc_ids"]


def test_at_most_five_documents(client):
    r = client.post("/api/chat", json={"question": "תשווה", "doc_ids": [f"d{i}" for i in range(6)]})
    assert r.status_code == 422


def test_folder_icon_create_edit_clear(client):
    name = "בדיקת סמל " + uuid.uuid4().hex[:6]
    try:
        assert client.post("/api/collections", json={"name": name, "icon": "🏠"}).json()["icon"] == "🏠"
        row = next(c for c in client.get("/api/collections").json()["collections"] if c["name"] == name)
        assert row["icon"] == "🏠"
        # renaming without an icon keeps the icon
        renamed = name + "ב"
        assert client.patch(f"/api/collections/{name}", json={"name": renamed}).json()["icon"] == "🏠"
        name = renamed
        res = client.patch(f"/api/collections/{name}", json={"name": name, "icon": "🏗️"}).json()
        assert res["icon"] == "🏗️" and res["name"] == name
        assert client.patch(f"/api/collections/{name}", json={"name": name, "icon": ""}).json()["icon"] is None
    finally:
        client.delete(f"/api/collections/{name}")


@pytest.mark.parametrize("icon", ["abc", "<b>", "🏠🏠🏠🏠🏠🏠🏠🏠🏠", "1"])
def test_folder_icon_must_be_one_emoji(client, icon):
    r = client.post("/api/collections", json={"name": "סמל-לא-חוקי", "icon": icon})
    assert r.status_code in (400, 422), r.text
