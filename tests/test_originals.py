"""The sample folder's original files (PDF, Word, scanned), the Word page preview,
and the one-time cleanup of old uploads."""
import pytest

from app.config import DOCS_DIR
from app.ingest import CONTENT_VERSION, clear_old_uploads, seed_original
from app.parsing import docx_paragraphs, extract_text
from tests.conftest import requires_db

SEED_IDS = sorted(p.stem for p in DOCS_DIR.glob("*.md"))


def test_every_sample_document_has_a_real_original():
    kinds = {}
    for doc_id in SEED_IDS:
        path = seed_original(doc_id)
        assert path is not None and path.parent.name == "originals", doc_id
        kinds[doc_id] = "scan" if path.name.endswith(".scan.pdf") else path.suffix
    assert sorted(kinds.values()).count(".pdf") >= 2
    assert sorted(kinds.values()).count(".docx") >= 2
    assert sorted(kinds.values()).count("scan") >= 2


def test_seed_original_never_leaves_the_docs_folder():
    for bad in ("../../app/config", "..\\..\\.env", "originals/../../../README"):
        assert seed_original(bad) is None


def test_text_pdfs_have_a_text_layer_and_scans_do_not():
    for doc_id in SEED_IDS:
        path = seed_original(doc_id)
        if path.name.endswith(".scan.pdf"):
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            assert not (reader.pages[0].extract_text() or "").strip(), f"{path.name} must be image only"
            assert reader.pages[0].images, path.name
        elif path.suffix == ".pdf":
            parsed = extract_text(path.name, path.read_bytes())
            assert "הדגמה בלבד" in parsed.text, path.name


def test_word_preview_paragraphs():
    path = next(seed_original(d) for d in SEED_IDS if seed_original(d).suffix == ".docx")
    paras = docx_paragraphs(path.read_bytes())
    title = paras[0]
    assert title["bold"] and title["size"] >= 16 and title["text"]
    assert any(p["fill"] for p in paras), "the 'sample only' note is shaded"
    assert all(p["color"] is None or len(p["color"]) == 6 for p in paras)
    assert any("הדגמה בלבד" in p["text"] for p in paras)


def test_word_preview_ignores_unsafe_style_values():
    from tests.test_upload import _docx

    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    xml = (f'<?xml version="1.0"?><w:document {ns}><w:body><w:p><w:pPr><w:shd w:fill="red;background:url(x)"/></w:pPr>'
           '<w:r><w:rPr><w:color w:val="0;}*{x"/><w:sz w:val="9999"/></w:rPr><w:t>hi</w:t></w:r></w:p></w:body></w:document>')
    import io
    import zipfile

    buf = io.BytesIO(_docx(["x"]))
    out = io.BytesIO()
    with zipfile.ZipFile(buf) as src, zipfile.ZipFile(out, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, xml if item.filename == "word/document.xml" else src.read(item))
    (p,) = docx_paragraphs(out.getvalue())
    assert p == {"text": "hi", "size": 36, "bold": False, "center": False, "color": None, "fill": None}


@requires_db
def test_sample_folder_serves_originals_and_word_preview():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as client:
        docs = client.get("/api/documents?collection=demo").json()
        assert {d["original"] for d in docs} == {"pdf", "word"}
        assert sum(d["scanned"] for d in docs) >= 2
        for d in docs:
            r = client.get(f"/api/documents/{d['id']}/original")
            assert r.status_code == 200
            assert r.headers["content-type"].startswith(
                "application/pdf" if d["original"] == "pdf" else "application/vnd.openxmlformats")
            w = client.get(f"/api/documents/{d['id']}/word")
            if d["original"] == "word":
                assert w.status_code == 200 and w.json()["paragraphs"][0]["text"] == d["title"]
            else:
                assert w.status_code == 404
        # the text the AI read is still the source text: the Evals do not change
        one = docs[0]["id"]
        assert client.get(f"/api/documents/{one}/text").json()["text"].startswith("# ")


@requires_db
def test_clear_old_uploads_runs_once_per_version():
    from app import db

    with db.pool().connection() as conn, conn.transaction(force_rollback=True):
        conn.execute("INSERT INTO collections (name) VALUES ('pytest_old') ON CONFLICT DO NOTHING")
        conn.execute("""INSERT INTO documents (id, title, doc_type, collection, source)
                        VALUES ('up_pytest_old', 'old', 'other', 'pytest_old', 'upload')""")
        db.set_meta(conn, "content_version", "0")
        assert clear_old_uploads(conn) >= 1
        assert conn.execute("SELECT count(*) FROM documents WHERE source = 'upload'").fetchone()[0] == 0
        assert [r[0] for r in conn.execute("SELECT name FROM collections").fetchall()] == ["demo"]
        assert db.get_meta(conn, "content_version") == CONTENT_VERSION
        assert clear_old_uploads(conn) is None  # second start: nothing happens
        assert conn.execute("SELECT count(*) FROM documents WHERE source = 'seed'").fetchone()[0] == len(SEED_IDS)


pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
