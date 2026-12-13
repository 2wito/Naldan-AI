import pytest

from app.evals import load_golden, score_question


def test_score_first_hit():
    s = score_question(["a#1"], ["a#1", "b#2", "c#3"], k=3)
    assert s["precision"] == pytest.approx(1 / 3)
    assert s["recall"] == 1.0
    assert s["rr"] == 1.0


def test_score_late_hit_and_miss():
    assert score_question(["a#1"], ["x", "y", "a#1"], k=3)["rr"] == pytest.approx(1 / 3)
    miss = score_question(["a#1"], ["x", "y", "a#1"], k=2)
    assert miss == {"precision": 0.0, "recall": 0.0, "rr": 0.0, "hit": False, "first_rank": None}


def test_golden_set_shape():
    golden = load_golden()
    assert 14 <= len(golden) <= 20
    assert sum("prefix" in q["tags"] for q in golden) >= 5
    unanswerable = [q for q in golden if "unanswerable" in q["tags"]]
    assert 2 <= len(unanswerable) <= 3
    assert all(not q["expected"] for q in unanswerable)
