"""Text extraction from uploaded files: PDF, DOCX, TXT/MD, and photos (JPG/PNG).

Returns plain text plus notes about what was done, shown in the UI.
Scanned PDFs and photos go through OCR (app/ocr.py) when it is configured, and are rejected otherwise.
"""
import io
import re
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree

from app import ocr as ocr_service

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}
ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"} | IMAGE_EXTENSIONS
MAX_PAGES = 60
MAX_OCR_PAGES = 10
MIN_CHARS_PER_PAGE = 40  # below this a PDF is probably scanned images

HEB_RE = re.compile(r"[א-ת]")
LATIN_RE = re.compile(r"[A-Za-z]")
# Very common Hebrew words: if their reversed forms dominate a line, the PDF
# stored the line in visual (right-to-left drawn) order.
COMMON_HE = {"של", "את", "על", "עם", "או", "כי", "לא", "זה", "הוא", "היא", "כל", "יש", "אם", "גם",
             "השוכר", "המשכיר", "הדירה", "החוזה", "שכירות", "תאריך", "סעיף"}
REVERSED_HE = {w[::-1] for w in COMMON_HE}
NON_HEB_RUN_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.,:/$%\-]*")


class ParseError(ValueError):
    """Shown to the user as is (Hebrew message)."""


@dataclass
class ParsedFile:
    text: str
    kind: str
    pages: int | None = None
    notes: list[str] = field(default_factory=list)
    ocr: ocr_service.OcrResult | None = None


def detect_language(text: str) -> str:
    he, en = len(HEB_RE.findall(text)), len(LATIN_RE.findall(text))
    if he + en == 0:
        return "other"
    share = he / (he + en)
    return "he" if share > 0.7 else "en" if share < 0.3 else "mixed"


def _fix_line_direction(line: str) -> tuple[str, bool]:
    words = re.findall(r"[א-ת]+", line)
    rev_hits = sum(w in REVERSED_HE for w in words)
    fwd_hits = sum(w in COMMON_HE for w in words)
    if rev_hits <= fwd_hits or rev_hits == 0:
        return line, False
    flipped = line[::-1]
    # Numbers and Latin words were reversed too: put them back.
    flipped = NON_HEB_RUN_RE.sub(lambda m: m.group(0)[::-1], flipped)
    return flipped, True


def fix_reversed_hebrew(text: str) -> tuple[str, int]:
    lines, fixed = [], 0
    for line in text.splitlines():
        new, changed = _fix_line_direction(line)
        lines.append(new)
        fixed += changed
    return "\n".join(lines), fixed


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _parse_pdf(data: bytes) -> ParsedFile:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ParseError("הקובץ מוגן בסיסמה. צריך להעלות גרסה בלי הגנה.")
        pages = len(reader.pages)
        if pages > MAX_PAGES:
            raise ParseError(f"יש בקובץ {pages} עמודים. המקסימום הוא {MAX_PAGES}.")
        text = "\n\n".join((p.extract_text() or "") for p in reader.pages)
    except PdfReadError as e:
        raise ParseError(f"לא הצלחתי לקרוא את ה-PDF: {e}") from e
    text = _clean(text)
    if len(text) < MIN_CHARS_PER_PAGE * max(pages, 1):
        # Almost no text layer: a scanned PDF. Read it with OCR instead.
        if pages > MAX_OCR_PAGES:
            raise ParseError(f"זה PDF סרוק עם {pages} עמודים. ל-OCR המקסימום הוא {MAX_OCR_PAGES} עמודים.")
        return _ocr_file(data, "pdf", pages)
    notes = [f"PDF: {pages} עמודים"]
    text, fixed = fix_reversed_hebrew(text)
    if fixed:
        notes.append(f"תוקן כיוון של {fixed} שורות בעברית שנשמרו הפוכות ב-PDF")
    return ParsedFile(text, "pdf", pages, notes)


W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _parse_docx(data: bytes) -> ParsedFile:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as e:
        raise ParseError("זה לא קובץ DOCX תקין.") from e
    root = ElementTree.fromstring(xml)
    paragraphs = []
    for p in root.iter(f"{W_NS}p"):
        parts = []
        for node in p.iter():
            if node.tag == f"{W_NS}t" and node.text:
                parts.append(node.text)
            elif node.tag == f"{W_NS}tab":
                parts.append("\t")
            elif node.tag in (f"{W_NS}br", f"{W_NS}cr"):
                parts.append("\n")
        paragraphs.append("".join(parts))
    return ParsedFile(_clean("\n".join(paragraphs)), "docx", None, ["DOCX: טקסט מתוך הפסקאות"])


HEX_RE = re.compile(r"^[0-9A-Fa-f]{6}$")
MAX_PREVIEW_PARAGRAPHS = 400


def docx_paragraphs(data: bytes) -> list[dict]:
    """The paragraphs of a DOCX with the little formatting a page preview needs: size in points,
    bold, centered, text color and background. Values are validated, so they are safe to put in CSS."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as e:
        raise ParseError("זה לא קובץ DOCX תקין.") from e
    root = ElementTree.fromstring(xml)
    out = []
    for p in root.iter(f"{W_NS}p"):
        text = "".join(n.text or "" if n.tag == f"{W_NS}t" else "\t" if n.tag == f"{W_NS}tab" else ""
                       for n in p.iter())
        ppr = p.find(f"{W_NS}pPr")
        style = ppr.find(f"{W_NS}pStyle") if ppr is not None else None
        style = (style.get(f"{W_NS}val") or "") if style is not None else ""
        jc = ppr.find(f"{W_NS}jc") if ppr is not None else None
        shd = ppr.find(f"{W_NS}shd") if ppr is not None else None
        sz = p.find(f".//{W_NS}rPr/{W_NS}sz")
        color = p.find(f".//{W_NS}rPr/{W_NS}color")
        try:
            size = int(sz.get(f"{W_NS}val")) / 2 if sz is not None else 12
        except (TypeError, ValueError):
            size = 12
        if style.lower().startswith("title"):
            size = max(size, 20)
        elif style.lower().startswith("heading"):
            size = max(size, 15)
        fill = shd.get(f"{W_NS}fill") if shd is not None else None
        fg = color.get(f"{W_NS}val") if color is not None else None
        out.append({
            "text": text,
            "size": min(max(size, 8), 36),
            "bold": p.find(f".//{W_NS}b") is not None or style.lower().startswith(("title", "heading")),
            "center": jc is not None and jc.get(f"{W_NS}val") == "center",
            "color": fg if fg and HEX_RE.match(fg) else None,
            "fill": fill if fill and HEX_RE.match(fill) else None,
        })
        if len(out) >= MAX_PREVIEW_PARAGRAPHS:
            break
    return out


def _parse_text(data: bytes) -> ParsedFile:
    for enc in ("utf-8-sig", "cp1255", "latin-1"):  # cp1255 = old Windows Hebrew
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    note = "טקסט" if enc == "utf-8-sig" else f"טקסט בקידוד {enc}"
    return ParsedFile(_clean(text), "text", None, [note])


def _ocr_file(data: bytes, kind: str, pages: int | None) -> ParsedFile:
    if not ocr_service.ocr_available():
        what = "PDF סרוק (תמונה בלי שכבת טקסט)" if kind == "pdf" else "תמונה"
        raise ParseError(f"זה {what}, וצריך OCR כדי לקרוא אותו. OCR לא מוגדר בסביבה הזו "
                         "(צריך Azure AI Document Intelligence).")
    try:
        res = ocr_service.run_ocr(data)
    except ocr_service.OcrError as e:
        raise ParseError(str(e)) from e
    text, fixed = fix_reversed_hebrew(_clean(res.text))
    notes = [f"OCR ({ocr_service.MODEL}): {res.pages} עמודים, {res.words} מילים, ביטחון ממוצע {res.avg_confidence:.0%}"]
    if res.low_confidence_words:
        notes.append(f"{res.low_confidence_words} מילים בביטחון נמוך, כדאי לבדוק מול המקור")
    if pages and res.pages < pages:
        notes.append(f"רק {res.pages} מתוך {pages} עמודים עובדו (שכבת F0 של Document Intelligence קוראת רק 2 עמודים)")
    if fixed:
        notes.append(f"תוקן כיוון של {fixed} שורות בעברית")
    return ParsedFile(text, f"{kind}-ocr", res.pages or pages, notes, ocr=res)


def _check_image(data: bytes) -> None:
    if not (data[:3] == b"\xff\xd8\xff" or data[:8] == b"\x89PNG\r\n\x1a\n"):
        raise ParseError("זה לא קובץ JPG או PNG תקין.")


def extract_text(filename: str, data: bytes) -> ParsedFile:
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext not in ALLOWED_EXTENSIONS:
        hint = " קובץ Word ישן (DOC) צריך לשמור קודם כ-DOCX." if ext == ".doc" else ""
        raise ParseError(f"סוג קובץ לא נתמך ({ext or 'בלי סיומת'}). אפשר להעלות PDF, DOCX, TXT, MD, JPG או PNG.{hint}")
    if ext in IMAGE_EXTENSIONS:
        _check_image(data)
        parsed = _ocr_file(data, "image", None)
    elif ext == ".pdf":
        parsed = _parse_pdf(data)
    elif ext == ".docx":
        parsed = _parse_docx(data)
    else:
        parsed = _parse_text(data)
    if len(parsed.text) < 50:
        raise ParseError("לא נמצא בקובץ מספיק טקסט לעבוד איתו.")
    return parsed
