"""Build files to upload by hand in the Documents tab (upload-samples/).

They are not part of the built-in sample folder: they exist so you can show the whole
upload flow in a demo (parsing, OCR, field extraction, tags, questions) with every kind
of file the site takes:

    PDF        exported from Word, with a text layer
    Word       a .docx (Hebrew right to left, and one English document)
    scanned    an image-only PDF, and a JPG "photo" of a form: both go through OCR

Everything in these documents is fictional and every file says so.

Run: python scripts/make_upload_samples.py   (Windows with Microsoft Word for the PDFs; Chrome or Edge and pillow for the scans)
"""
import io
import tempfile
from pathlib import Path

import subprocess

from make_seed_originals import SCAN_CSS, make_docx, page_html, parse, scan_page

ROOT = Path(__file__).resolve().parents[1]
SRC = Path(__file__).resolve().parent / "upload_samples"
OUT = ROOT / "upload-samples"

# source -> (output file name, kind)
FILES = {
    "sale_nof_hapark_herzliya": ("חוזה מכר - נוף הפארק הרצליה.pdf", "pdf"),
    "lease_apartment_bavli_tlv": ("הסכם שכירות דירה - בבלי תל אביב.pdf", "pdf"),
    "tama38_weizmann_raanana": ("הסכם תמא 38 - ויצמן רעננה.docx", "docx"),
    "supervision_report_ramat_hahayal": ("דוח פיקוח שבועי - רמת החייל.docx", "docx"),
    "subcontract_aluminium_en": ("Subcontract - Aluminium works Herzliya.docx", "docx_en"),
    "buyer_letter_delay_scan": ("מכתב רוכשים - איחור במסירה (סרוק).pdf", "scan_pdf"),
    "change_order_form_scan": ("טופס שינויים - נוף הפארק (צילום).jpg", "scan_jpg"),
}


def make_pdf(title, blocks, tmp: Path) -> bytes:
    """Write the document in Word and export it to PDF with Word itself, the way an office makes a PDF.
    (A browser's "print to PDF" stores Hebrew lines in drawing order, so numbers come out of order
    when the text is read back. Word keeps the reading order.)"""
    src, out = tmp / "doc.docx", tmp / "doc.pdf"
    src.write_bytes(make_docx(title, blocks))
    out.unlink(missing_ok=True)
    script = (f"$w = New-Object -ComObject Word.Application; $w.Visible = $false; "
              f"$d = $w.Documents.Open('{src}', $false, $true); $d.ExportAsFixedFormat('{out}', 17); "
              f"$d.Close($false); $w.Quit()")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, capture_output=True, timeout=180)
    return out.read_bytes()


def ltr_docx(title, blocks) -> bytes:
    """make_docx writes right-to-left Hebrew: rebuild it left to right for the English file."""
    import zipfile

    src = zipfile.ZipFile(io.BytesIO(make_docx(title, blocks)))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for info in src.infolist():
            data = src.read(info.filename).decode("utf-8")
            if info.filename == "word/document.xml":
                data = (data.replace("<w:bidi/>", "").replace("<w:rtl/>", "")
                        .replace('w:ascii="David" w:hAnsi="David" w:cs="David"', 'w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"')
                        .replace("הדגמה בלבד - כל הנתונים בדויים.", "Demo only – all data is fictional."))
            z.writestr(info, data)
    return buf.getvalue()


def main() -> None:
    OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        for i, (src, (name, kind)) in enumerate(FILES.items()):
            title, blocks = parse((SRC / f"{src}.md").read_text(encoding="utf-8"))
            if kind == "pdf":
                data = make_pdf(title, blocks, tmp)
            elif kind == "docx":
                data = make_docx(title, blocks)
            elif kind == "docx_en":
                data = ltr_docx(title, blocks)
            else:
                img = scan_page(page_html(title, blocks, SCAN_CSS, scan=True), tmp, seed=100 + i)
                out = io.BytesIO()
                if kind == "scan_pdf":
                    img.save(out, "PDF", resolution=150)
                else:
                    img.save(out, "JPEG", quality=80)
                data = out.getvalue()
            (OUT / name).write_bytes(data)
            print(f"{len(data):>9} bytes  {name}")


if __name__ == "__main__":
    main()
