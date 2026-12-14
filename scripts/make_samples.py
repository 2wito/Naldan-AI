"""Build the fictional test files in every supported format (data/samples/), used by the upload tests.

All four are fictional: people, companies and addresses are invented, and every
file says so. They cover the formats and languages the upload path supports:
a Hebrew lease (MD), an English lease (PDF), a Hebrew sale contract (DOCX), an
English maintenance procedure (TXT), and a scanned Hebrew lease-renewal addendum:
an image-only PDF with no text layer, which needs OCR.

Run: python scripts/make_samples.py   (output is committed; rerun after editing)
The scanned file needs two dev-only packages: pip install pillow python-bidi
"""
import io
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parents[1] / "data" / "samples"

LEASE_HE = """# חוזה שכירות בלתי מוגנת - רחוב הדוגמה 14, רמת גן

> מסמך לדוגמה בלבד. כל השמות, הכתובות והפרטים בדויים.

נחתם ביום 15/07/2026 בין:
המשכיר: אורי דוגמני
השוכרת: מיכל בדיונית

## 1. הנכס
כתובת הנכס: רחוב הדוגמה 14, דירה 9, רמת גן. דירת 3 חדרים בקומה 4, כולל מרפסת שמש ומחסן.

## 2. תקופת השכירות
תקופת השכירות היא 12 חודשים. תחילת השכירות: 01/08/2026 וסיום השכירות: 31/07/2027.
לשוכרת אופציה להאריך את השכירות ב-12 חודשים נוספים, בהודעה בכתב 60 יום לפני תום התקופה.

## 3. דמי שכירות
דמי השכירות החודשיים הם 7,200 ש"ח, שישולמו ב-1 לכל חודש בהעברה בנקאית.
דמי השכירות צמודים למדד המחירים לצרכן, והם יעודכנו בתחילת תקופת האופציה.
על איחור של יותר מ-7 ימים בתשלום ישולם קנס של 150 ש"ח.

## 4. בטחונות
השוכרת תמסור פיקדון בסך 14,400 ש"ח במעמד החתימה. הפיקדון יוחזר תוך 30 יום מסיום השכירות, בניכוי נזקים אם יהיו.

## 5. תשלומים שוטפים
השוכרת תשלם ארנונה, חשמל, מים, גז וועד בית לאורך כל תקופת השכירות.

## 6. חניה
לדירה צמודה חניה אחת בחניון התת-קרקעי, מספר 31.

## 7. בעלי חיים
אסור להחזיק בעלי חיים בדירה ללא הסכמה מראש ובכתב של המשכיר.

## 8. תיקונים ותחזוקה
המשכיר אחראי לתיקון כל קלקול שאינו נובע משימוש לא סביר, תוך 14 יום מקבלת הודעה. תקלה דחופה (נזילה, הפסקת חשמל, דוד שמש) תתוקן תוך 48 שעות.
השוכרת אחראית לתיקונים שוטפים קטנים, כמו החלפת נורות וברזים מטפטפים.

## 9. סיום מוקדם
השוכרת רשאית לסיים את החוזה לפני תום התקופה בהודעה מוקדמת של 60 יום, ובתנאי שתציע שוכר חלופי מתאים.
"""

LEASE_EN = """RESIDENTIAL LEASE AGREEMENT
SAMPLE DOCUMENT ONLY. All names, companies and addresses are fictional.

This Residential Lease Agreement is made as of June 20, 2026 between Bluebonnet Example Rentals LLC ("Landlord") and Casey Placeholder ("Tenant").

1. PROPERTY
Landlord leases to Tenant the premises located at 4512 Demo Creek Drive, Apt 210, Austin, TX 78704 (the "Premises").

2. TERM
The lease term is a 12-month term that commences on July 1, 2026 and ends on June 30, 2027.

3. RENT
Tenant shall pay monthly rent of $1,950.00, due on the 1st day of each month.
A late fee of $75 applies if rent is not received by the 3rd day of the month.
Rent may increase by up to 4% at renewal, with 60 days written notice.

4. SECURITY DEPOSIT
Upon signing, Tenant shall pay a security deposit of $1,950.00, returned within 30 days after move-out less any lawful deductions.

5. UTILITIES
Tenant pays electricity and internet. Landlord pays water, sewer and trash collection.

6. PARKING
One reserved parking space (No. 18) is included with the Premises.

7. PETS
Pets are allowed with Landlord approval, limited to two pets, with an additional pet deposit of $300.

8. MAINTENANCE AND REPAIRS
Landlord shall make necessary repairs within 7 days of written notice. Emergency repairs (no heat, no water, flooding) will be handled within 24 hours.
Tenant shall replace light bulbs and HVAC filters.

9. TERMINATION
Either party may terminate a month-to-month renewal with 30 days written notice. Early termination of the initial term requires a fee equal to one month of rent.
"""

SALE_HE = [
    "חוזה מכר דירה",
    "מסמך לדוגמה בלבד. כל השמות, הכתובות והפרטים בדויים.",
    "נחתם ביום 02/09/2026 בין המוכר: גיל לדוגמה, לבין הקונה: רונית בדויה.",
    "1. הנכס",
    "המוכר מוכר לקונה דירת 4 חדרים ברחוב הניסיון 8, דירה 12, הרצליה, הידועה כגוש 6500 חלקה 77 תת-חלקה 12, כולל חניה ומחסן.",
    "2. התמורה",
    "מחיר הדירה הוא 3,450,000 ש\"ח, כולל כל הצמודות.",
    "3. מועדי תשלום",
    "תשלום ראשון בסך 345,000 ש\"ח (10%) במעמד החתימה.",
    "תשלום שני בסך 1,380,000 ש\"ח עד 01/11/2026.",
    "יתרת התמורה בסך 1,725,000 ש\"ח במועד מסירת החזקה, מתוך משכנתא שהקונה תיטול.",
    "4. מסירת החזקה",
    "החזקה בדירה תימסר לקונה ביום 01/01/2027, כשהדירה פנויה מכל אדם וחפץ.",
    "5. מיסים",
    "מס שבח יחול על המוכר. מס רכישה יחול על הקונה.",
    "6. הפרה",
    "הפרה יסודית של החוזה תחייב את הצד המפר בפיצוי מוסכם של 10% ממחיר הדירה.",
    "7. עורכי דין",
    "כל צד ייוצג על ידי עורך דין מטעמו וישא בשכר טרחתו.",
]

PROCEDURE_EN = """MAINTENANCE REQUEST PROCEDURE - EXAMPLE PROPERTY MANAGEMENT
SAMPLE DOCUMENT ONLY. The company and all details are fictional.

1. PURPOSE
This procedure defines how tenants report maintenance problems and how quickly the management team responds.

2. HOW TO REPORT
Tenants report problems through the tenant portal or by phone to the service desk, Sunday to Thursday, 08:00-18:00.
Every request receives a ticket number within 2 hours.

3. PRIORITY LEVELS
Emergency: flooding, gas smell, no electricity in the whole unit, a broken main door lock. Response within 4 hours, 24/7.
Urgent: no hot water, a broken refrigerator supplied by the landlord, a leaking pipe. Response within 1 business day.
Routine: dripping faucet, a stuck window, wall paint. Response within 5 business days.

4. ACCESS TO THE UNIT
The technician will coordinate a visit at least 24 hours in advance, except in emergencies.

5. COSTS
Repairs caused by normal wear are paid by the landlord. Damage caused by the tenant or guests is charged to the tenant after a written estimate.

6. ESCALATION
If a request is not handled within the stated time, the tenant may escalate to the property manager, who must reply within 1 business day.
"""


def make_pdf(text: str) -> bytes:
    """One or more pages of Helvetica text (ASCII), with a correct xref table."""
    lines = []
    for raw in text.splitlines():
        # wrap at ~92 characters so lines stay on the page
        while len(raw) > 92:
            cut = raw.rfind(" ", 0, 92)
            cut = cut if cut > 0 else 92
            lines.append(raw[:cut])
            raw = raw[cut:].lstrip()
        lines.append(raw)
    per_page = 50
    pages = [lines[i:i + per_page] for i in range(0, len(lines), per_page)]

    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    objs: list[bytes] = []  # object N is objs[N-1]
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(b"")  # pages, filled below
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for page in pages:
        ops = ["BT", "/F1 10 Tf", "50 800 Td", "15 TL"] + [f"({esc(l)}) Tj T*" for l in page] + ["ET"]
        stream = "\n".join(ops).encode("latin-1")
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        content_id = len(objs)
        objs.append(b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Contents %d 0 R "
                    b"/Resources << /Font << /F1 3 0 R >> >> >>" % content_id)
        kids.append(len(objs))
    objs[1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))

    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def make_docx(paragraphs: list[str]) -> bytes:
    """Minimal valid DOCX: content types, package rels and a right-to-left document body."""
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(
        f'<w:p><w:pPr><w:bidi/></w:pPr><w:r><w:rPr><w:rtl/></w:rPr><w:t xml:space="preserve">{escape(p)}</w:t></w:r></w:p>'
        for p in paragraphs
    )
    files = {
        "[Content_Types].xml": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>"
        ),
        "_rels/.rels": (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>'
        ),
        "word/document.xml": (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="{ns}"><w:body>{body}</w:body></w:document>'
        ),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, xml in files.items():
            # fixed timestamp so rebuilding gives the same bytes (same sha256)
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, xml)
    return buf.getvalue()


RENEWAL_SCANNED_HE = [
    ("title", "נספח לחוזה שכירות - חידוש לתקופת האופציה"),
    ("small", "מסמך לדוגמה בלבד. כל השמות, הכתובות והפרטים בדויים."),
    ("", ""),
    ("body", "נספח זה נחתם ביום 20/05/2027 ומצורף לחוזה השכירות מיום 15/07/2026."),
    ("body", "המשכיר: אורי דוגמני"),
    ("body", "השוכרת: מיכל בדיונית"),
    ("body", "הנכס: רחוב הדוגמה 14, דירה 9, רמת גן."),
    ("", ""),
    ("head", "1. חידוש התקופה"),
    ("body", "השוכרת מימשה את האופציה. תקופת השכירות מוארכת ב-12 חודשים,"),
    ("body", "מיום 01/08/2027 ועד יום 31/07/2028."),
    ("", ""),
    ("head", "2. דמי שכירות"),
    ("body", "דמי השכירות החודשיים בתקופת האופציה הם 7,450 ש\"ח,"),
    ("body", "וישולמו ב-1 לכל חודש בהעברה בנקאית."),
    ("", ""),
    ("head", "3. פיקדון"),
    ("body", "הפיקדון יוגדל ל-14,900 ש\"ח. ההפרש ישולם עד 01/08/2027."),
    ("", ""),
    ("head", "4. שאר התנאים"),
    ("body", "כל יתר תנאי החוזה המקורי נשארים בתוקף ללא שינוי."),
    ("", ""),
    ("body", "חתימת המשכיר: ____________        חתימת השוכרת: ____________"),
]


def make_scanned_pdf(lines: list[tuple[str, str]]) -> bytes:
    """Render text to a slightly rotated, noisy grayscale page and save it as an image-only PDF."""
    import random

    from bidi.algorithm import get_display  # Pillow draws left to right: reorder Hebrew to visual order
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    width, height, margin = 1240, 1754, 110  # A4 at 150 dpi
    fonts = {
        "title": ImageFont.truetype("arialbd.ttf", 40),
        "head": ImageFont.truetype("arialbd.ttf", 32),
        "body": ImageFont.truetype("arial.ttf", 30),
        "small": ImageFont.truetype("arial.ttf", 24),
    }
    page = Image.new("L", (width, height), 246)
    draw = ImageDraw.Draw(page)
    y = margin
    for style, text in lines:
        if not text:
            y += 26
            continue
        font = fonts[style]
        visual = get_display(text)
        w = draw.textlength(visual, font=font)
        x = (width - w) / 2 if style == "title" else width - margin - w  # right-aligned, like a Hebrew page
        draw.text((x, y), visual, font=font, fill=35)
        y += int(font.size * 1.65)
    rng = random.Random(7)  # fixed seed: the committed file does not change on every run
    noise = page.load()
    for _ in range(9000):  # scanner speckles
        px, py = rng.randrange(width), rng.randrange(height)
        noise[px, py] = rng.choice((150, 190, 215))
    page = page.rotate(0.8, resample=Image.BICUBIC, fillcolor=246).filter(ImageFilter.GaussianBlur(0.6))
    buf = io.BytesIO()
    page.convert("RGB").save(buf, "PDF", resolution=150)
    return buf.getvalue()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "lease_ramat_gan_he.md").write_text(LEASE_HE, encoding="utf-8")
    (OUT / "lease_austin_en.pdf").write_bytes(make_pdf(LEASE_EN))
    (OUT / "sale_herzliya_he.docx").write_bytes(make_docx(SALE_HE))
    (OUT / "maintenance_procedure_en.txt").write_text(PROCEDURE_EN, encoding="utf-8")
    (OUT / "lease_renewal_scanned_he.pdf").write_bytes(make_scanned_pdf(RENEWAL_SCANNED_HE))
    for p in sorted(OUT.iterdir()):
        print(f"{p.name:32} {p.stat().st_size:>6} bytes")


if __name__ == "__main__":
    main()
