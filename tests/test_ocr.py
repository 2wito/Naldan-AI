"""OCR for scanned files. Azure Document Intelligence is replaced by a fake HTTP service
(httpx.MockTransport) that answers like the real REST API: 202 + Operation-Location, then the result."""
import dataclasses
import json

import httpx
import pytest

from app import ocr
from app.config import settings
from app.extraction import extract_fields
from tests.conftest import SAMPLES_DIR
from app.parsing import ParseError, extract_text
from tests.conftest import requires_db

SCANNED = "lease_renewal_scanned_he.pdf"
# What the read model returns for the sample scan (text in reading order, per-word confidence).
OCR_TEXT = """נספח לחוזה שכירות - חידוש לתקופת האופציה
מסמך לדוגמה בלבד. כל השמות, הכתובות והפרטים בדויים.
נספח זה נחתם ביום 20/05/2027 ומצורף לחוזה השכירות מיום 15/07/2026.
המשכיר: אורי דוגמני
השוכרת: מיכל בדיונית
הנכס: רחוב הדוגמה 14, דירה 9, רמת גן.
1. חידוש התקופה
השוכרת מימשה את האופציה. תקופת השכירות מוארכת ב-12 חודשים,
מיום 01/08/2027 ועד יום 31/07/2028.
2. דמי שכירות
דמי השכירות החודשיים בתקופת האופציה הם 7,450 ש"ח,
וישולמו ב-1 לכל חודש בהעברה בנקאית.
3. פיקדון
הפיקדון יוגדל ל-14,900 ש"ח. ההפרש ישולם עד 01/08/2027."""


def _result(text=OCR_TEXT, low=2):
    words = [{"content": w, "confidence": 0.99} for w in text.split()]
    for w in words[:low]:
        w["confidence"] = 0.55
    return {"status": "succeeded", "analyzeResult": {"content": text, "pages": [{"pageNumber": 1, "words": words}]}}


@pytest.fixture
def fake_ocr(monkeypatch):
    """Turn OCR on with a fake service. Returns the requests it received, and .state to change its answers."""

    class Calls(list):
        state: dict

    calls = Calls()
    state = {"submit_status": 202, "result": _result()}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.method == "POST":
            assert request.headers["Ocp-Apim-Subscription-Key"] == "test-key"
            assert ":analyze" in request.url.path and "prebuilt-read" in request.url.path
            if state["submit_status"] != 202:
                return httpx.Response(state["submit_status"], json={"error": {"message": "InvalidContent"}})
            return httpx.Response(202, headers={"Operation-Location": "https://fake.test/op/1", "Retry-After": "0"})
        return httpx.Response(200, json=state["result"])

    monkeypatch.setattr(ocr, "settings", dataclasses.replace(
        settings, docintel_endpoint="https://fake.test/", docintel_key="test-key"))
    monkeypatch.setattr(ocr, "_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr(ocr.time, "sleep", lambda s: None)
    calls.state = state
    return calls


def test_scanned_pdf_without_ocr_is_rejected_clearly():
    data = (SAMPLES_DIR / SCANNED).read_bytes()
    with pytest.raises(ParseError, match="OCR"):
        extract_text(SCANNED, data)


def test_image_without_ocr_is_rejected_and_fake_images_too():
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 200
    with pytest.raises(ParseError, match="OCR"):
        extract_text("photo.png", png)
    with pytest.raises(ParseError, match="JPG או PNG"):
        extract_text("photo.jpg", b"not an image at all" * 10)


def test_old_doc_format_gets_a_hint():
    with pytest.raises(ParseError, match="DOCX"):
        extract_text("old.doc", b"x" * 200)


def test_scanned_pdf_goes_through_ocr(fake_ocr):
    parsed = extract_text(SCANNED, (SAMPLES_DIR / SCANNED).read_bytes())
    assert parsed.kind == "pdf-ocr" and parsed.pages == 1
    assert parsed.ocr.low_confidence_words == 2 and 0.9 < parsed.ocr.avg_confidence < 1
    assert any("OCR" in n for n in parsed.notes) and any("ביטחון נמוך" in n for n in parsed.notes)
    assert len(fake_ocr) == 2  # submit + one poll
    # The rest of the pipeline works on the OCR text exactly like on a normal file.
    fields = extract_fields(parsed.text, SCANNED, "he")["fields"]
    assert fields["monthly_rent"]["value"] == 7450.0 and fields["monthly_rent"]["verified"]


def test_photo_goes_through_ocr(fake_ocr):
    parsed = extract_text("contract_photo.jpg", b"\xff\xd8\xff" + b"0" * 500)
    assert parsed.kind == "image-ocr" and "7,450" in parsed.text


def test_ocr_service_error_is_reported(fake_ocr):
    fake_ocr.state["submit_status"] = 400
    with pytest.raises(ParseError, match="InvalidContent"):
        extract_text(SCANNED, (SAMPLES_DIR / SCANNED).read_bytes())


def test_ocr_failed_status_is_reported(fake_ocr):
    fake_ocr.state["result"] = {"status": "failed", "error": {"message": "CorruptFile"}}
    with pytest.raises(ParseError, match="CorruptFile"):
        extract_text(SCANNED, (SAMPLES_DIR / SCANNED).read_bytes())


def test_parse_result_counts_confidence():
    r = ocr.parse_result(_result("a b c d", low=1)["analyzeResult"])
    assert (r.words, r.low_confidence_words, r.pages) == (4, 1, 1)
    assert r.avg_confidence == round((0.55 + 0.99 * 3) / 4, 3)


@requires_db
def test_scanned_sample_full_ingest_and_question(fake_ocr):
    from app import db
    from app.agent import run_chat
    from app.ingest import ingest_upload

    folder = "pytest_ocr"
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM documents WHERE collection = %s", (folder,))
        conn.execute("INSERT INTO collections (name) VALUES (%s) ON CONFLICT DO NOTHING", (folder,))
    try:
        res = ingest_upload(SCANNED, (SAMPLES_DIR / SCANNED).read_bytes(), folder)
        steps = {s["step"]: s for s in res["processing"]["steps"]}
        assert steps["ocr"]["pages"] == 1 and steps["ocr"]["low_confidence_words"] == 2
        assert steps["parse"]["kind"] == "pdf-ocr"
        json.dumps(res)  # the processing trace must stay JSON-serializable
        out = run_chat("כמה שכירות משלמים בתקופת האופציה?", doc_id=res["id"])
        assert out["found_in_sources"] and "7,450" in out["answer"]
    finally:
        with db.pool().connection() as conn:
            conn.execute("DELETE FROM documents WHERE collection = %s", (folder,))
            conn.execute("DELETE FROM collections WHERE name = %s", (folder,))
