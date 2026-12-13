import pytest

from app.retrieval import rrf_fuse


def test_rrf_scores():
    scores = rrf_fuse({"vector": [1, 2, 3], "keyword": [3, 1]}, k=60)
    assert scores[1] == pytest.approx(1 / 61 + 1 / 62)
    assert scores[2] == pytest.approx(1 / 62)
    assert scores[3] == pytest.approx(1 / 63 + 1 / 61)


def test_rrf_rewards_agreement():
    # doc 9 is 2nd in both lists, docs 1/2 are 1st in only one list
    scores = rrf_fuse({"a": [1, 9], "b": [2, 9]})
    assert scores[9] > scores[1] == scores[2]


def test_rrf_empty():
    assert rrf_fuse({"a": [], "b": []}) == {}
