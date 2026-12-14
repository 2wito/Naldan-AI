"""Developer documents: sale-contract fields, a partly linked price, and reloading the samples."""
from pathlib import Path

import pytest

from app.config import DOCS_DIR

SALE = (DOCS_DIR / "sale_ganei_haprahim.md").read_text(encoding="utf-8")


def test_sale_contract_fields_are_extracted_with_quotes():
    from app.extraction import _extract_mock

    data, _ = _extract_mock(SALE, "sale.md", "he")
    f = {k: v["value"] for k, v in data["fields"].items() if v["value"] is not None}
    assert data["doc_type"] == "sale_contract"
    assert f["purchase_price"] == 3450000 and f["area_sqm"] == 128 and f["rooms"] == 5
    assert f["delivery_date"] == "2028-09-30"
    assert "תשומות הבנייה" in f["indexation"] and "40%" in f["indexation"]
    assert "חוק המכר" in f["buyer_guarantee"]
    for k in ("purchase_price", "delivery_date", "indexation"):
        assert data["fields"][k]["quote"] in SALE  # every value comes with a quote from the text


def test_hebrew_month_dates():
    from app.extraction import _he_date

    assert _he_date("30 בספטמבר 2028") == "2028-09-30"
    assert _he_date("1 במרץ 2027") == "2027-03-01"
    assert _he_date("15.01.2026") == "2026-01-15"


@pytest.mark.parametrize("pct", [0, -5, 150])
def test_linked_share_must_be_a_percent(pct):
    from app import cpi

    with pytest.raises(cpi.CpiError, match="אחוז"):
        cpi.index_amount(1000, "2026-01-01", None, "construction", pct)


def test_unknown_index_is_refused():
    from app import cpi

    with pytest.raises(cpi.CpiError, match="מדד לא מוכר"):
        cpi.index_amount(1000, "2026-01-01", None, "gold")


def test_linked_share_must_appear_in_the_text():
    from app.agent import _grounded

    evidence = ["40% מהתמורה צמודים למדד תשומות הבנייה למגורים. התמורה היא 3,450,000 ש\"ח. נחתם ביום 15 בינואר 2026."]
    assert _grounded(3450000, "2026-01-15", evidence, 40) == []
    assert _grounded(3450000, "2026-01-15", evidence, 60) == ["החלק הצמוד 60%"]  # 60% is not linked in the text


def test_sample_content_signature_follows_the_files(tmp_path, monkeypatch):
    from app import ingest

    (tmp_path / "a.md").write_text("# א\n## 1. ב\nג", encoding="utf-8")
    (tmp_path / "deals.csv").write_text("city\n", encoding="utf-8")
    monkeypatch.setattr(ingest, "DOCS_DIR", tmp_path)
    monkeypatch.setattr(ingest, "DATA_DIR", tmp_path)
    first = ingest.seed_signature()
    assert ingest.seed_signature() == first
    (tmp_path / "a.md").write_text("# א\n## 1. ב\nד", encoding="utf-8")
    assert ingest.seed_signature() != first  # an edited sample document reloads on the next start
