"""Uploads: parsing, generic chunking, field extraction + grounding, and the full
upload -> scoped chat flow (mock provider). Lease texts below are fictional test fixtures."""
import io
import zipfile

import pytest

from app.chunking import chunk_text
from app.extraction import extract_fields, quote_found, _norm_for_match
from app.parsing import ParseError, detect_language, extract_text, fix_reversed_hebrew
from tests.conftest import requires_db

EN_LEASE = """RESIDENTIAL LEASE AGREEMENT
This Residential Lease Agreement is made as of March 1, 2026 between Harbor Lane Properties LLC ("Landlord") and Jordan Example ("Tenant").

1. PROPERTY
Landlord leases to Tenant the premises located at 1200 Sample Avenue, Unit 4B, Los Angeles, CA 90012 (the "Premises").

2. TERM
The lease term is a 12-month term that commences on April 1, 2026 and ends on March 31, 2027.

3. RENT
Tenant shall pay monthly rent of $2,850.00, due on the 1st day of each month. A late fee of $95 applies after the 5th day.

4. SECURITY DEPOSIT
Upon signing, Tenant shall pay a security deposit of $2,850.00, refundable under California law.

5. PETS
No pets are allowed on the Premises without prior written consent of Landlord.

6. NOTICE
Either party may end a month-to-month renewal with 30 days written notice.
"""

EN_LEASE_2 = """RESIDENTIAL LEASE AGREEMENT
This lease is made as of May 2, 2026 between Canyon Example Homes ("Landlord") and Riley Sample ("Tenant").

1. PROPERTY
The premises located at 88 Test Street, Los Angeles, CA 90026 are leased to Tenant.

2. TERM
The term commences on June 1, 2026 and ends on May 31, 2027.

3. RENT
Tenant shall pay monthly rent of $3,150.00 on the 1st of each month.

4. PETS
Pets are allowed, limited to one cat.
"""

HE_LEASE = """חוזה שכירות לדוגמה
המשכיר: ישראל דוגמה
השוכר: נועה בדיקה

1. הנכס
כתובת הנכס: רחוב הניסוי 7, רעננה

2. תקופה
תחילת השכירות: 01/05/2026 וסיום השכירות: 30/04/2027.

3. דמי שכירות
דמי השכירות החודשיים הם 6,400 ש"ח, שישולמו בראשון לכל חודש.

4. בטחונות
השוכר ימסור פיקדון בסך 12,800 ש"ח.

5. בעלי חיים
מותר להחזיק כלב אחד בדירה.
"""


def _docx(paragraphs: list[str]) -> bytes:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    xml = f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    return buf.getvalue()


def _pdf(lines: list[str]) -> bytes:
    """Minimal one-page text PDF (Helvetica, ASCII), with a correct xref table."""
    ops = ["BT", "/F1 11 Tf", "50 780 Td", "14 TL"]
    for line in lines:
        safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        ops.append(f"({safe}) Tj T*")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


# --- parsing ---------------------------------------------------------------------
def test_parse_txt_and_language():
    parsed = extract_text("lease.txt", EN_LEASE.encode("utf-8"))
    assert parsed.kind == "text" and "1200 Sample Avenue" in parsed.text
    assert detect_language(parsed.text) == "en"
    assert detect_language(HE_LEASE) == "he"


def test_parse_docx():
    parsed = extract_text("lease.docx", _docx(EN_LEASE.splitlines()))
    assert parsed.kind == "docx" and "monthly rent of $2,850.00" in parsed.text


def test_parse_pdf_and_extract_fields():
    parsed = extract_text("lease.pdf", _pdf(EN_LEASE.splitlines()))
    assert parsed.kind == "pdf" and parsed.pages == 1
    assert "monthly rent of $2,850.00" in parsed.text
    fields = extract_fields(parsed.text, "lease.pdf", "en")["fields"]
    assert fields["monthly_rent"]["value"] == 2850.0 and fields["monthly_rent"]["verified"]


def test_parse_rejects_scanned_pdf():
    with pytest.raises(ParseError, match="סרוק"):
        extract_text("scan.pdf", _pdf([]))


def test_parse_rejects_unsupported_and_empty():
    with pytest.raises(ParseError):
        extract_text("photo.png", b"x" * 100)
    with pytest.raises(ParseError):
        extract_text("empty.txt", b"hi")


def test_fix_reversed_hebrew_line():
    reversed_line = "השוכר ישלם את דמי השכירות"[::-1]
    fixed, n = fix_reversed_hebrew(reversed_line + "\nשורה תקינה של השוכר")
    assert n == 1
    assert fixed.splitlines()[0] == "השוכר ישלם את דמי השכירות"
    # Visual-order PDFs flip the letters but usually keep digit runs left-to-right.
    visual = 'ח"ש 6400 םלשי רכושה'
    fixed2, _ = fix_reversed_hebrew(visual)
    assert fixed2 == 'השוכר ישלם 6400 ש"ח'


# --- chunking ----------------------------------------------------------------------
def test_chunk_sections_english():
    chunks, strategy = chunk_text("Lease", EN_LEASE, "en")
    assert strategy == "sections"
    assert all(c.content.startswith("[Lease | Section") for c in chunks)
    joined = "\n".join(c.body for c in chunks)
    # nothing lost: every clause line is still somewhere in the chunks
    for line in ("monthly rent of $2,850.00", "No pets are allowed", "30 days written notice"):
        assert line in joined


def test_chunk_paragraphs_when_no_structure():
    text = "\n\n".join(f"Paragraph {i} about the building and the lease terms." for i in range(40))
    chunks, strategy = chunk_text("Notes", text, "en")
    assert strategy == "paragraphs" and len(chunks) >= 1


# --- extraction + grounding -------------------------------------------------------------
def test_extract_english_lease_fields_are_verified():
    out = extract_fields(EN_LEASE, "lease.txt", "en")
    f = out["fields"]
    assert out["doc_type"] == "lease"
    assert f["monthly_rent"]["value"] == 2850.0 and f["currency"]["value"] == "USD"
    assert f["security_deposit"]["value"] == 2850.0
    assert f["start_date"]["value"] == "2026-04-01" and f["end_date"]["value"] == "2027-03-31"
    assert f["pets_allowed"]["value"] is False
    assert f["city"]["value"] == "Los Angeles"
    assert "Harbor Lane Properties LLC" in f["landlord"]["value"]
    assert all(v["verified"] for v in f.values()), {k: v for k, v in f.items() if not v["verified"]}
    assert "Los Angeles" in out["tags"]


def test_extract_hebrew_lease_fields():
    out = extract_fields(HE_LEASE, "lease.txt", "he")
    f = out["fields"]
    assert f["monthly_rent"]["value"] == 6400.0 and f["currency"]["value"] == "ILS"
    assert f["security_deposit"]["value"] == 12800.0
    assert f["start_date"]["value"] == "2026-05-01"
    assert f["pets_allowed"]["value"] is True
    assert f["landlord"]["value"] == "ישראל דוגמה"


def test_grounding_rejects_invented_quote():
    norm = _norm_for_match(EN_LEASE)
    assert quote_found("monthly rent of $2,850.00", norm)
    assert not quote_found("monthly rent of $9,999.00", norm)
    assert not quote_found(None, norm)


# --- full flow against the DB -------------------------------------------------------------
TEST_COLLECTION = "pytest_LA"


@pytest.fixture(scope="module")
def uploaded():
    from app import db
    from app.ingest import ensure_ingested, ingest_upload

    ensure_ingested()
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM documents WHERE collection = %s", (TEST_COLLECTION,))
        conn.execute("INSERT INTO collections (name) VALUES (%s) ON CONFLICT DO NOTHING", (TEST_COLLECTION,))
    docs = [
        ingest_upload("lease_a.txt", EN_LEASE.encode("utf-8"), TEST_COLLECTION),
        ingest_upload("lease_b.docx", _docx(EN_LEASE_2.splitlines()), TEST_COLLECTION),
    ]
    yield docs
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM documents WHERE collection = %s", (TEST_COLLECTION,))
        conn.execute("DELETE FROM collections WHERE name = %s", (TEST_COLLECTION,))


@requires_db
def test_upload_processing_trace(uploaded):
    steps = {s["step"]: s for s in uploaded[0]["processing"]["steps"]}
    assert set(steps) == {"parse", "extract", "chunk", "embed"}
    assert steps["chunk"]["chunks"] >= 3 and steps["extract"]["verified"] >= 5


@requires_db
def test_duplicate_upload_rejected(uploaded):
    from app.ingest import UploadError, ingest_upload

    with pytest.raises(UploadError):
        ingest_upload("again.txt", EN_LEASE.encode("utf-8"), TEST_COLLECTION)


@requires_db
def test_scoped_search_stays_in_folder(uploaded):
    from app.retrieval import search

    res = search("monthly rent", mode="hybrid", top_k=5, collection=TEST_COLLECTION)
    assert res["results"] and all(r["collection"] == TEST_COLLECTION for r in res["results"])
    assert res["scope"]["exact_scan"] is True
    demo = search("monthly rent", mode="hybrid", top_k=5, collection="demo")
    assert all(r["collection"] == "demo" for r in demo["results"])


@requires_db
def test_chat_hebrew_question_about_one_english_document(uploaded):
    from app.agent import run_chat

    out = run_chat("כמה שכירות משלמים פה?", doc_id=uploaded[0]["id"])
    assert out["found_in_sources"] is True
    assert "2,850" in out["answer"]
    assert out["citations"][0]["section"] == "fields"
    tools = [s["name"] for s in out["trace"]["steps"] if s["type"] == "tool"]
    assert "get_document_fields" in tools
    fields_step = next(s for s in out["trace"]["steps"] if s.get("name") == "get_document_fields")
    assert fields_step["params"]["doc_id"] == uploaded[0]["id"]


@requires_db
def test_chat_english_question_about_folder_gives_average(uploaded):
    from app.agent import run_chat

    out = run_chat("What is the monthly rent here?", collection=TEST_COLLECTION)
    assert out["found_in_sources"] is True
    assert "Average: $3,000" in out["answer"]
    assert {c["doc_id"] for c in out["citations"]} == {d["id"] for d in uploaded}


@requires_db
def test_scope_is_enforced_even_if_model_asks_wider(uploaded):
    from app.agent import tool_get_document_fields

    ctx = {"doc_id": None, "collection": TEST_COLLECTION, "defenses": True,
           "security": {"pii_masked": {}}, "field_docs": set()}
    _, detail = tool_get_document_fields({"collection": None, "doc_id": None}, ctx)
    assert detail["params"]["collection"] == TEST_COLLECTION
    assert {d["doc_id"] for d in detail["documents"]} == {d["id"] for d in uploaded}


# --- sample files (the "קבצים לדוגמה" button) ---------------------------------------
def test_sample_files_parse_and_extract():
    from pathlib import Path

    from app.main import SAMPLES, SAMPLES_DIR

    types = {}
    for name, meta in SAMPLES.items():
        if meta.get("requires_ocr"):
            continue  # needs Azure Document Intelligence: covered with a fake service in test_ocr.py
        data = (SAMPLES_DIR / name).read_bytes()
        parsed = extract_text(name, data)
        out = extract_fields(parsed.text, name, detect_language(parsed.text))
        types[name] = out["doc_type"]
        assert all(v["verified"] for v in out["fields"].values()), name
        assert "לדוגמה" in parsed.text or "SAMPLE DOCUMENT" in parsed.text, f"{name} must say it is fictional"
    assert types == {
        "lease_ramat_gan_he.md": "lease",
        "lease_austin_en.pdf": "lease",
        "sale_herzliya_he.docx": "sale_contract",
        "maintenance_procedure_en.txt": "procedure",
    }
    assert {p.suffix for p in Path(SAMPLES_DIR).iterdir()} == {".md", ".pdf", ".docx", ".txt"}


def test_sample_endpoint_rejects_unknown_names():
    from fastapi import HTTPException

    from app.main import CollectionRequest, ingest_sample

    for bad in ("../../.env", "app/config.py", "nope.txt"):
        with pytest.raises(HTTPException) as e:
            ingest_sample(bad, CollectionRequest(name="whatever"))
        assert e.value.status_code == 404


@requires_db
def test_samples_flow_and_rag_question():
    from app import db
    from app.agent import run_chat
    from app.main import SAMPLES, CollectionRequest, ingest_sample, list_samples

    folder = "pytest_samples"
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM documents WHERE collection = %s", (folder,))
        conn.execute("INSERT INTO collections (name) VALUES (%s) ON CONFLICT DO NOTHING", (folder,))
    try:
        assert [f["name"] for f in list_samples()["files"]] == list(SAMPLES)
        ids = {name: ingest_sample(name, CollectionRequest(name=folder))["id"]
               for name, meta in SAMPLES.items() if not meta.get("requires_ocr")}
        # fields question about the English PDF, asked in Hebrew
        out = run_chat("כמה שכירות משלמים פה?", doc_id=ids["lease_austin_en.pdf"])
        assert out["found_in_sources"] and "1,950" in out["answer"]
        # content question answered from the chunks of the procedure (RAG, not fields)
        out = run_chat("What is the response time for an emergency?", collection=folder)
        assert out["found_in_sources"] and "4 hours" in out["answer"]
        assert any(c["doc_id"] == ids["maintenance_procedure_en.txt"] for c in out["citations"])
    finally:
        with db.pool().connection() as conn:
            conn.execute("DELETE FROM documents WHERE collection = %s", (folder,))
            conn.execute("DELETE FROM collections WHERE name = %s", (folder,))


@requires_db
def test_fields_tool_ignores_invented_doc_id(uploaded):
    from app.agent import tool_get_document_fields

    ctx = {"doc_id": None, "collection": TEST_COLLECTION, "defenses": True,
           "security": {"pii_masked": {}}, "field_docs": set()}
    _, detail = tool_get_document_fields({"collection": TEST_COLLECTION, "doc_id": "Austin_Apartment_Lease"}, ctx)
    assert detail["ignored_doc_id"] == "Austin_Apartment_Lease"
    assert {d["doc_id"] for d in detail["documents"]} == {d["id"] for d in uploaded}


@requires_db
def test_fields_tool_without_scope_does_not_return_every_document(uploaded):
    """No folder selected: an invented id is treated as a title, never as "give me everything"."""
    import json as _json
    from app.agent import tool_get_document_fields

    ctx = {"doc_id": None, "collection": None, "defenses": True, "security": {"pii_masked": {}}, "field_docs": set()}
    out, detail = tool_get_document_fields({"collection": None, "doc_id": "אחוזה 120"}, ctx)
    assert detail["ignored_doc_id"] == "אחוזה 120" and detail["documents"] == []   # seed docs have no fields
    assert "search_documents" in _json.loads(out)["note"]
    title = next(d["title"] for d in uploaded if d["title"])
    _, detail = tool_get_document_fields({"collection": None, "doc_id": title}, ctx)
    assert detail["documents"] and all(d["title"].lower() == title.lower() for d in detail["documents"])


@requires_db
def test_document_text_for_upload_and_seed(uploaded):
    from app.main import document_text

    out = document_text(uploaded[0]["id"])
    assert "monthly rent of $2,850.00" in out["text"] and out["source"] == "upload"
    seed = document_text("lease_ahuza_120")
    assert seed["source"] == "seed" and len(seed["text"]) > 200


def test_document_text_unknown_is_404():
    from fastapi import HTTPException

    from app.main import document_text

    try:
        document_text("../../.env")
    except HTTPException as e:
        assert e.status_code == 404
        return
    except Exception:  # no DB in this environment
        pytest.skip("no database")
    raise AssertionError("expected 404")


@requires_db
def test_rename_folder_moves_documents():
    from fastapi import HTTPException

    from app import db
    from app.ingest import ingest_upload
    from app.main import CollectionRequest, rename_collection

    old, new = "pytest_rename_a", "pytest_rename_b"
    with db.pool().connection() as conn:
        for n in (old, new):
            conn.execute("DELETE FROM documents WHERE collection = %s", (n,))
            conn.execute("DELETE FROM collections WHERE name = %s", (n,))
        conn.execute("INSERT INTO collections (name) VALUES (%s)", (old,))
    try:
        doc = ingest_upload("rename.txt", HE_LEASE.encode("utf-8"), old)
        assert rename_collection(old, CollectionRequest(name=new)) == {"name": new, "documents": 1}
        with db.pool().connection() as conn:
            assert conn.execute("SELECT collection FROM documents WHERE id = %s", (doc["id"],)).fetchone()[0] == new
            assert not conn.execute("SELECT 1 FROM collections WHERE name = %s", (old,)).fetchone()
        for bad_from, bad_to, code in (("demo", "x", 400), (new, "demo", 400), (new, "a/b", 400), ("missing_x", "y", 404)):
            with pytest.raises(HTTPException) as e:
                rename_collection(bad_from, CollectionRequest(name=bad_to))
            assert e.value.status_code == code
    finally:
        with db.pool().connection() as conn:
            for n in (old, new):
                conn.execute("DELETE FROM documents WHERE collection = %s", (n,))
                conn.execute("DELETE FROM collections WHERE name = %s", (n,))


def test_index_fills_site_url_for_link_previews():
    from fastapi.testclient import TestClient

    from app.main import app

    r = TestClient(app).get("/", headers={"host": "example.test", "x-forwarded-proto": "https"})
    assert r.status_code == 200
    assert 'content="https://example.test/og.png"' in r.text and "__SITE_URL__" not in r.text
    r = TestClient(app).get("/", headers={"host": "evil.test\"><script>"})
    assert "<script>\"" not in r.text and "evil.test\"" not in r.text


# --- the original file, as uploaded ---------------------------------------------------------
@pytest.fixture(scope="module")
def api_client():
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        yield c


def _png() -> bytes:
    import struct
    import zlib

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    raw = b"\x00\xff\xff\xff"  # one white pixel
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


@requires_db
def test_original_text_file_is_served_as_uploaded(uploaded, api_client):
    doc = uploaded[0]
    r = api_client.get(f"/api/documents/{doc['id']}/original")
    assert r.status_code == 200 and r.content == EN_LEASE.encode("utf-8")
    assert r.headers["content-type"].startswith("text/plain")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in r.headers["content-security-policy"]  # nothing in it can run
    assert r.headers["content-disposition"].startswith("inline")
    listed = {d["id"]: d for d in api_client.get(f"/api/documents?collection={TEST_COLLECTION}").json()}
    assert listed[doc["id"]]["original"] == "text"
    assert api_client.get(f"/api/documents/{doc['id']}").json()["original"] == "text"


@requires_db
def test_original_word_file_downloads(uploaded, api_client):
    r = api_client.get(f"/api/documents/{uploaded[1]['id']}/original")
    assert r.status_code == 200 and r.content[:2] == b"PK"
    assert r.headers["content-disposition"].startswith("attachment")  # browsers cannot show .docx
    assert api_client.get(f"/api/documents/{uploaded[1]['id']}").json()["original"] == "word"


@requires_db
def test_original_image_and_pdf_keep_their_type(api_client):
    """Stored straight in the DB row: parsing images needs OCR, which the tests do not have."""
    from app import db

    png = _png()
    pdf = b"%PDF-1.4\n% test file\n"
    with db.pool().connection() as conn:
        for i, (name, data) in enumerate([("photo.png", png), ("scan.pdf", pdf)]):
            conn.execute("""INSERT INTO documents (id, title, doc_type, collection, source, filename, original)
                            VALUES (%s, %s, 'other', %s, 'upload', %s, %s) ON CONFLICT (id) DO NOTHING""",
                         (f"pytest_orig_{i}", name, TEST_COLLECTION, name, data))
    try:
        r = api_client.get("/api/documents/pytest_orig_0/original")
        assert r.content == png and r.headers["content-type"] == "image/png" and "sandbox" in r.headers["content-security-policy"]
        r = api_client.get("/api/documents/pytest_orig_1/original")
        assert r.content == pdf and r.headers["content-type"] == "application/pdf"
        assert "content-security-policy" not in r.headers  # the browser's PDF viewer does not run in a sandbox
        r = api_client.get("/api/documents/pytest_orig_1/original?download=true")
        assert r.headers["content-disposition"].startswith("attachment")
        kinds = {d["id"]: d["original"] for d in api_client.get(f"/api/documents?collection={TEST_COLLECTION}").json()}
        assert kinds["pytest_orig_0"] == "image" and kinds["pytest_orig_1"] == "pdf"
    finally:
        with db.pool().connection() as conn:
            conn.execute("DELETE FROM documents WHERE id LIKE 'pytest_orig_%'")


@requires_db
def test_original_of_seed_and_missing_documents(api_client):
    from app import db

    seed = api_client.get("/api/documents?collection=demo").json()[0]
    assert seed["original"] == "text"
    r = api_client.get(f"/api/documents/{seed['id']}/original")
    assert r.status_code == 200 and len(r.content) > 100
    assert api_client.get("/api/documents/no-such-doc/original").status_code == 404
    with db.pool().connection() as conn:  # an upload from before originals were kept
        conn.execute("""INSERT INTO documents (id, title, doc_type, collection, source, filename)
                        VALUES ('pytest_orig_old', 'old.pdf', 'other', %s, 'upload', 'old.pdf')
                        ON CONFLICT (id) DO NOTHING""", (TEST_COLLECTION,))
    try:
        r = api_client.get("/api/documents/pytest_orig_old/original")
        assert r.status_code == 404 and "לא נשמר" in r.json()["detail"]
        assert api_client.get("/api/documents/pytest_orig_old").json()["original"] is None
    finally:
        with db.pool().connection() as conn:
            conn.execute("DELETE FROM documents WHERE id = 'pytest_orig_old'")
