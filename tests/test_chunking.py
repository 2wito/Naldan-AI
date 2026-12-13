from app.chunking import parse_document
from app.config import DOCS_DIR

SAMPLE = """# חוזה לדוגמה
<!-- type: lease -->

> disclaimer that should be skipped

## 1. הצדדים
שורה ראשונה.

## 2. דמי שכירות
דמי השכירות הם 5,000 ש"ח.
שורה נוספת.
"""


def test_splits_by_section_with_header():
    doc = parse_document("sample", SAMPLE)
    assert doc.title == "חוזה לדוגמה"
    assert doc.doc_type == "lease"
    assert [c.section for c in doc.chunks] == [1, 2]
    second = doc.chunks[1]
    assert second.heading == "דמי שכירות"
    assert second.content.startswith("[חוזה לדוגמה | סעיף 2. דמי שכירות]")
    assert "שורה נוספת." in second.body
    assert "disclaimer" not in doc.chunks[0].content


def test_all_data_docs_parse():
    files = list(DOCS_DIR.glob("*.md"))
    assert len(files) == 8
    for f in files:
        doc = parse_document(f.stem, f.read_text(encoding="utf-8"))
        assert doc.chunks, f.name
        assert doc.doc_type != "other", f.name
