"""Build the "original files" of the built-in sample documents (data/docs/originals/).

The sample folder is indexed from the Markdown sources in data/docs/, so the text the
AI reads and the Evals stay exactly the same. This script renders each source the way
a real office would have it, so the viewer can show a real file:

    PDF      a typeset document with a text layer  (Chrome/Edge headless, print to PDF)
    Word     a .docx with real headings, right to left
    scanned  a page photo with no text layer: tilted, grey, with scanner speckles

Everything in these documents is fictional and every file says so.

Run: python scripts/make_seed_originals.py   (output is committed; rerun after editing a source)
Needs Chrome or Edge on the machine, plus the dev-only packages: pip install pillow
"""
import html
import io
import random
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "data" / "docs"
OUT = DOCS / "originals"

# Which format each sample document gets. Keep it a mix: the viewer shows each kind.
FORMATS = {
    "sale_ganei_haprahim": "pdf",
    "renewal_sokolov_herzliya": "pdf",
    "procedure_warranty": "pdf",
    "lease_alon_hayam_tower": "docx",
    "fitout_herzliya_pituach": "docx",
    "notice_lobby_works": "docx",
    "spec_ganei_haprahim": "scan",
    "handover_ganei_haprahim_24": "scan",
}
EXT = {"pdf": ".pdf", "docx": ".docx", "scan": ".scan.pdf"}

BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "google-chrome", "chromium", "msedge",
]


# ------------------------------------------------------------------ source
def parse(md: str) -> tuple[str, list[tuple[str, str]]]:
    """Title plus blocks: ('note', text) for the "sample only" line, ('h', text), ('p', text)."""
    title, blocks = "", []
    for line in md.splitlines():
        line = line.strip()
        if not line or line.startswith("<!--"):
            continue
        if line.startswith("# "):
            title = line[2:].strip()
        elif line.startswith("## "):
            blocks.append(("h", line[3:].strip()))
        elif line.startswith(">"):
            blocks.append(("note", line.lstrip("> ").strip()))
        else:
            blocks.append(("p", re.sub(r"^[-*]\s+", "• ", line)))
    return title, blocks


# ------------------------------------------------------------------ HTML for PDF and scan
PDF_CSS = """
@page { size: A4; margin: 22mm 20mm 20mm; }
body { font-family: "David", "Frank Ruehl", "Times New Roman", serif; font-size: 12.5pt; line-height: 1.6;
       color: #1d1d1f; direction: rtl; }
.top { display: flex; justify-content: space-between; align-items: baseline; border-bottom: 2px solid #1d1d1f;
       padding-bottom: 6pt; margin-bottom: 14pt; font-family: Arial, sans-serif; font-size: 9pt; color: #555; }
h1 { font-size: 19pt; margin: 0 0 10pt; line-height: 1.3; }
h2 { font-size: 13.5pt; margin: 16pt 0 4pt; }
p { margin: 0 0 5pt; }
.note { font-family: Arial, sans-serif; font-size: 9.5pt; background: #f2f2f2; border-right: 3px solid #888;
        padding: 5pt 9pt; margin: 0 0 12pt; }
.foot { margin-top: 26pt; display: flex; gap: 60pt; font-size: 11pt; }
.foot span { border-top: 1px solid #333; padding-top: 3pt; min-width: 130pt; text-align: center; }
"""

SCAN_CSS = """
html, body { margin: 0; background: #fff; }
body { width: 1240px; padding: 95px 105px; box-sizing: border-box; direction: rtl; color: #222;
       font-family: "Courier New", "Arial", sans-serif; font-size: 23px; line-height: 1.55; }
h1 { font-family: Arial, sans-serif; font-size: 34px; margin: 0 0 18px; text-align: center; }
h2 { font-family: Arial, sans-serif; font-size: 26px; margin: 22px 0 6px; }
p { margin: 0 0 6px; }
.note { font-size: 19px; text-align: center; margin: 0 0 24px; }
.stamp { margin-top: 40px; display: inline-block; border: 3px solid #555; color: #555; padding: 6px 18px;
         font-family: Arial, sans-serif; font-size: 22px; transform: rotate(-4deg); }
"""


def page_html(title: str, blocks, css: str, scan: bool) -> str:
    body = []
    for kind, text in blocks:
        t = html.escape(text)
        body.append(f"<h2>{t}</h2>" if kind == "h" else f'<p class="note">{t}</p>' if kind == "note" else f"<p>{t}</p>")
    if scan:
        tail = '<div class="stamp">התקבל · עותק סרוק · הדגמה בלבד</div>'
        head = ""
    else:
        head = '<div class="top"><span>Nadlan Copilot · מסמכי דוגמה</span><span>הדגמה בלבד - כל הנתונים בדויים</span></div>'
        tail = '<div class="foot"><span>חתימה</span><span>חתימה</span></div>'
    return (f'<!doctype html><html lang="he" dir="rtl"><head><meta charset="utf-8"><title>{html.escape(title)}</title>'
            f"<style>{css}</style></head><body>{head}<h1>{html.escape(title)}</h1>{''.join(body)}{tail}</body></html>")


def browser() -> str:
    for b in BROWSERS:
        found = b if Path(b).exists() else shutil.which(b)
        if found:
            return found
    sys.exit("Chrome or Edge is needed to render the PDFs.")


def run_browser(args: list[str]) -> None:
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run([browser(), "--headless=new", "--disable-gpu", "--no-first-run",
                        f"--user-data-dir={profile}", *args], check=True, capture_output=True, timeout=120)


def make_pdf(title, blocks, tmp: Path) -> bytes:
    src, out = tmp / "doc.html", tmp / "doc.pdf"
    src.write_text(page_html(title, blocks, PDF_CSS, scan=False), encoding="utf-8")
    run_browser(["--no-pdf-header-footer", f"--print-to-pdf={out}", src.as_uri()])
    return out.read_bytes()


def make_scan(title, blocks, tmp: Path, seed: int) -> bytes:
    """Screenshot the page, then make it look like a photocopy, and save it as an image-only PDF."""
    buf = io.BytesIO()
    scan_page(page_html(title, blocks, SCAN_CSS, scan=True), tmp, seed).save(buf, "PDF", resolution=150)
    return buf.getvalue()


def scan_page(page: str, tmp: Path, seed: int):
    """Render one page of HTML and make it look like a photocopy. Returns an RGB image."""
    from PIL import Image, ImageFilter, ImageOps

    src, shot = tmp / "scan.html", tmp / "scan.png"
    src.write_text(page, encoding="utf-8")
    run_browser(["--hide-scrollbars", "--window-size=1240,1754", f"--screenshot={shot}", src.as_uri()])
    page = ImageOps.grayscale(Image.open(shot))
    page = page.point(lambda v: 246 if v > 200 else max(25, v - 10))  # photocopy contrast, off-white paper
    rng = random.Random(seed)  # fixed seed: the committed file does not change on every run
    px = page.load()
    w, h = page.size
    for _ in range(14000):  # scanner speckles
        px[rng.randrange(w), rng.randrange(h)] = rng.choice((120, 170, 205))
    for _ in range(3):  # faint vertical streaks from a dirty glass
        x = rng.randrange(w)
        for y in range(h):
            px[x, y] = min(px[x, y], 215)
    page = page.rotate(rng.choice((-0.9, 0.7, 1.1)), resample=Image.BICUBIC, fillcolor=238)
    page = page.filter(ImageFilter.GaussianBlur(0.7))
    return page.convert("RGB")


# ------------------------------------------------------------------ Word
def make_docx(title: str, blocks) -> bytes:
    """A small valid DOCX: right-to-left paragraphs, a title, numbered headings and a grey note."""
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

    def para(text: str, size: int, bold=False, color="1D1D1F", shade=None, after=120, center=False) -> str:
        ppr = "<w:bidi/>" + ('<w:jc w:val="center"/>' if center else "") + f'<w:spacing w:after="{after}"/>'
        if shade:
            ppr += f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>'
        font = '<w:rFonts w:ascii="David" w:hAnsi="David" w:cs="David"/>'
        rpr = f'{font}<w:rtl/>{"<w:b/><w:bCs/>" if bold else ""}<w:color w:val="{color}"/><w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
        return f'<w:p><w:pPr>{ppr}</w:pPr><w:r><w:rPr>{rpr}</w:rPr><w:t xml:space="preserve">{escape(text)}</w:t></w:r></w:p>'

    parts = [para(title, 36, bold=True, after=200)]
    for kind, text in blocks:
        if kind == "h":
            parts.append(para(text, 28, bold=True, color="1F3A5F", after=80))
        elif kind == "note":
            parts.append(para(text, 20, color="555555", shade="F2F2F2", after=200))
        else:
            parts.append(para(text, 24))
    parts.append(para("הדגמה בלבד - כל הנתונים בדויים.", 18, color="888888", center=True))
    body = "".join(parts) + ('<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
                             '<w:pgMar w:top="1300" w:right="1200" w:bottom="1300" w:left="1200"/><w:bidi/></w:sectPr>')
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>"),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>'),
        "word/document.xml": (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                              f'<w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, xml in files.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))  # fixed time: same bytes each run
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, xml)
    return buf.getvalue()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.iterdir():
        old.unlink()
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        for i, (doc_id, kind) in enumerate(FORMATS.items()):
            title, blocks = parse((DOCS / f"{doc_id}.md").read_text(encoding="utf-8"))
            if kind == "pdf":
                data = make_pdf(title, blocks, tmp)
            elif kind == "scan":
                data = make_scan(title, blocks, tmp, seed=i)
            else:
                data = make_docx(title, blocks)
            path = OUT / f"{doc_id}{EXT[kind]}"
            path.write_bytes(data)
            print(f"{path.name:40} {len(data):>8} bytes")


if __name__ == "__main__":
    main()
