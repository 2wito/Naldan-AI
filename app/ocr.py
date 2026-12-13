"""OCR for scanned PDFs and photos, with Azure AI Document Intelligence (prebuilt-read model).

Plain REST over httpx: submit the file, then poll the operation until it finishes.
The result keeps per-word confidence, so the UI can say how sure the OCR was.
Without DOCINTEL_ENDPOINT/DOCINTEL_KEY there is no OCR: scanned files are rejected with a clear message.
"""
import time
from dataclasses import dataclass

import httpx

from app.config import settings

API_VERSION = "2024-11-30"
MODEL = "prebuilt-read"
LOW_CONFIDENCE = 0.8  # words below this are counted as "check against the original"
POLL_TIMEOUT_S = 90


class OcrError(Exception):
    """Shown to the user as is (Hebrew message)."""


@dataclass
class OcrResult:
    text: str
    pages: int
    avg_confidence: float
    low_confidence_words: int
    words: int
    ms: float


def ocr_available() -> bool:
    return bool(settings.docintel_endpoint and settings.docintel_key)


def ocr_cost(pages: int) -> float:
    return pages * settings.price_ocr_per_1k_pages / 1000


def _client() -> httpx.Client:  # replaced in tests
    return httpx.Client(timeout=60)


def run_ocr(data: bytes) -> OcrResult:
    if not ocr_available():
        raise OcrError("OCR לא מוגדר בסביבה הזו (צריך Azure AI Document Intelligence).")
    t0 = time.perf_counter()
    url = (f"{settings.docintel_endpoint.rstrip('/')}/documentintelligence/documentModels/"
           f"{MODEL}:analyze?api-version={API_VERSION}")
    headers = {"Ocp-Apim-Subscription-Key": settings.docintel_key}
    with _client() as client:
        r = client.post(url, content=data, headers={**headers, "Content-Type": "application/octet-stream"})
        if r.status_code != 202:
            raise OcrError(f"שירות ה-OCR דחה את הקובץ ({r.status_code}): {_error_message(r)}")
        op_url = r.headers["Operation-Location"]
        deadline = time.monotonic() + POLL_TIMEOUT_S
        while True:
            time.sleep(float(r.headers.get("Retry-After", 1)) if r.status_code == 202 else 1)
            r = client.get(op_url, headers=headers)
            body = r.json()
            status = body.get("status")
            if status == "succeeded":
                break
            if status == "failed" or r.status_code >= 400:
                raise OcrError(f"ה-OCR נכשל: {_error_message(r)}")
            if time.monotonic() > deadline:
                raise OcrError("ה-OCR לקח יותר מדי זמן. נסו קובץ קטן יותר.")
    return parse_result(body["analyzeResult"], (time.perf_counter() - t0) * 1000)


def parse_result(result: dict, ms: float = 0.0) -> OcrResult:
    pages = result.get("pages") or []
    conf = [w.get("confidence", 1.0) for p in pages for w in p.get("words") or []]
    # "content" is the full text in reading order; lines from "pages" are the fallback.
    text = result.get("content") or "\n".join(l["content"] for p in pages for l in p.get("lines") or [])
    return OcrResult(
        text=text,
        pages=len(pages),
        avg_confidence=round(sum(conf) / len(conf), 3) if conf else 0.0,
        low_confidence_words=sum(c < LOW_CONFIDENCE for c in conf),
        words=len(conf),
        ms=round(ms, 1),
    )


def _error_message(r: httpx.Response) -> str:
    try:
        err = r.json().get("error") or {}
        inner = err.get("innererror") or {}
        return str(inner.get("message") or err.get("message") or r.text)[:200]
    except ValueError:
        return r.text[:200]
