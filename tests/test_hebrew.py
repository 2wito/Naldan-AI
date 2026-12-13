from app import hebrew


def test_normalize_removes_niqqud_and_gershayim():
    assert hebrew.normalize("שָׁלוֹם") == "שלום"
    assert hebrew.normalize('7,800 ש"ח') == "7800 שח"
    assert hebrew.normalize("105 מ״ר") == "105 מר"
    assert hebrew.normalize("  Hello   World ") == "hello world"


def test_prefix_variants_strip_prefix():
    assert "דירה" in hebrew.prefix_variants("בדירה")
    assert hebrew.prefix_variants("למשכיר")[0] == "משכיר"
    assert "משכיר" in hebrew.prefix_variants("והמשכיר")


def test_short_words_not_cut():
    # residue must be >= 3 letters
    assert hebrew.prefix_variants("בית") == []
    assert hebrew.prefix_variants("של") == []


def test_non_hebrew_tokens_untouched():
    assert hebrew.prefix_variants("7800") == []
    assert hebrew.prefix_variants("hello") == []


def test_expand_keeps_original():
    assert hebrew.expand(["בדירה"])[:2] == ["בדירה", "דירה"]


def test_analyze_query_drops_stopwords():
    a = hebrew.analyze_query("מה גובה הערבות בדירה?")
    assert "מה" not in a["keywords"]
    assert "דירה" in a["expanded"]
    assert a["variants"]["בדירה"] == ["דירה"]
