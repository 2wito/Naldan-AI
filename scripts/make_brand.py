"""Build the brand images in static/: the link-preview card (og.png, 1200x630, used by
WhatsApp and other apps when the site's link is shared) and the app icons.

Dev-only dependencies: pillow, python-bidi (Hebrew is drawn in visual order).
Run: python scripts/make_brand.py
"""
from pathlib import Path

from bidi.algorithm import get_display
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "static"
FONTS = Path("C:/Windows/Fonts")
S = 2  # draw at 2x, then downscale for smooth edges

BLUE_TOP, BLUE_BOTTOM = (41, 151, 255), (0, 96, 201)
BG = (242, 242, 247)
INK = (0, 0, 0)
MUTED = (110, 110, 118)
PRIMARY = (0, 122, 255)
BUBBLE = (233, 233, 235)


def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / name), size * S)


BOLD = "segoeuib.ttf"
SEMI = "seguisb.ttf"
REG = "segoeui.ttf"


def he(text: str) -> str:
    return get_display(text)


def vertical_gradient(w: int, h: int, top, bottom) -> Image.Image:
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / max(h - 1, 1)
        c = tuple(round(a + (b - a) * t) for a, b in zip(top, bottom))
        for x in range(w):
            px[x, y] = c
    return img


def logo(size: int) -> Image.Image:
    """The blue tile with the house mark, same shapes as static/favicon.svg (64-unit grid)."""
    big = size * 4
    u = big / 64
    tile = vertical_gradient(big, big, BLUE_TOP, BLUE_BOTTOM).convert("RGBA")
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), radius=15 * u, fill=255)
    tile.putalpha(mask)
    d = ImageDraw.Draw(tile)
    d.line([(19 * u, 33.5 * u), (32 * u, 21 * u), (45 * u, 33.5 * u)], fill="white", width=round(5 * u), joint="curve")
    for x, y in ((19, 33.5), (45, 33.5), (32, 21)):  # round caps
        r = 2.5 * u
        d.ellipse((x * u - r, y * u - r, x * u + r, y * u + r), fill="white")
    d.rounded_rectangle((28.5 * u, 36 * u, 35.5 * u, 48 * u), radius=1.6 * u, fill="white")
    return tile.resize((size, size), Image.LANCZOS)


def text_right(d: ImageDraw.ImageDraw, right: int, y: int, text: str, f, fill) -> int:
    """Draw right-aligned (RTL) text; returns its width."""
    w = d.textlength(text, font=f)
    d.text((right - w, y), text, font=f, fill=fill)
    return int(w)


def og_card() -> Image.Image:
    W, H = 1200 * S, 630 * S
    img = Image.new("RGB", (W, H), BG)

    # Soft spectrum glow behind the chat card (the AI's colors), and a blue one behind the title.
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    g.ellipse((60 * S, 90 * S, 560 * S, 560 * S), fill=(180, 92, 255, 70))
    g.ellipse((200 * S, 160 * S, 620 * S, 600 * S), fill=(255, 61, 139, 45))
    g.ellipse((700 * S, -120 * S, 1300 * S, 360 * S), fill=(0, 122, 255, 38))
    glow = glow.filter(ImageFilter.GaussianBlur(90 * S))
    img.paste(glow, (0, 0), glow)
    d = ImageDraw.Draw(img)

    # Right column: logo, name, one line on what it does, three short facts.
    R = 1120 * S
    tile = logo(100 * S)
    img.paste(tile, (R - tile.width, 78 * S), tile)
    name_f = font(BOLD, 56)
    text_right(d, R - tile.width - 24 * S, 94 * S, "Nadlan Copilot", name_f, INK)
    text_right(d, R, 222 * S, he('עוזר AI למסמכי נדל"ן'), font(BOLD, 52), INK)
    text_right(d, R, 296 * S, he("מעלים חוזים ושואלים עליהם, בעברית או באנגלית."), font(REG, 26), MUTED)

    pill_f = font(SEMI, 26)
    y = 372 * S
    for label, color in (("כל תשובה עם ציטוט מהמסמך", (52, 199, 89)),
                         ("קורא גם סריקות ותמונות (OCR)", (255, 149, 0)),
                         ("רואים בדיוק מה קרה מאחורי התשובה", (175, 82, 222))):
        t = he(label)
        tw = d.textlength(t, font=pill_f)
        x1 = R - tw - 76 * S
        d.rounded_rectangle((x1, y, R, y + 54 * S), radius=27 * S, fill="white")
        d.text((R - 24 * S - tw, y + 9 * S), t, font=pill_f, fill=INK)
        cx, cy = x1 + 28 * S, y + 27 * S
        d.ellipse((cx - 7 * S, cy - 7 * S, cx + 7 * S, cy + 7 * S), fill=color)
        y += 70 * S

    text_right(d, R, 590 * S, he("הדגמה בלבד - כל הנתונים בדויים"), font(REG, 22), MUTED)

    # Left column: a chat card answering a real question from the sample documents.
    cx0, cy0, cx1, cy1 = 70 * S, 110 * S, 500 * S, 520 * S
    shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle((cx0, cy0 + 16 * S, cx1, cy1 + 16 * S), radius=36 * S, fill=(0, 0, 0, 40))
    shadow = shadow.filter(ImageFilter.GaussianBlur(24 * S))
    img.paste(shadow, (0, 0), shadow)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((cx0, cy0, cx1, cy1), radius=36 * S, fill="white")

    # Card header: spectrum tile + name
    spec = Image.new("RGB", (64 * S, 64 * S))
    sp = spec.load()
    stops = [(255, 107, 61), (255, 61, 139), (180, 92, 255), (61, 139, 255)]
    for yy in range(spec.height):
        for xx in range(spec.width):
            t = (xx + yy) / (spec.width + spec.height - 2) * (len(stops) - 1)
            i = min(int(t), len(stops) - 2)
            f = t - i
            sp[xx, yy] = tuple(round(a + (b - a) * f) for a, b in zip(stops[i], stops[i + 1]))
    m = Image.new("L", spec.size, 0)
    ImageDraw.Draw(m).rounded_rectangle((0, 0, spec.width - 1, spec.height - 1), radius=16 * S, fill=255)
    hx = cx1 - 32 * S - spec.width
    img.paste(spec, (hx, cy0 + 28 * S), m)
    d.text((hx + 17 * S, cy0 + 35 * S), "✦", font=ImageFont.truetype(str(FONTS / "seguisym.ttf"), 34 * S), fill="white")
    text_right(d, hx - 18 * S, cy0 + 34 * S, "Nadlan Copilot", font(SEMI, 26), INK)
    text_right(d, hx - 18 * S, cy0 + 68 * S, "gpt-4.1-mini · Azure OpenAI", font(REG, 18), MUTED)
    d.line((cx0, cy0 + 116 * S, cx1, cy0 + 116 * S), fill=(229, 229, 234), width=2 * S)

    # User bubble (blue, right-to-left reading puts it on the right edge in Hebrew UI: start side)
    bf = font(REG, 24)
    q = he("מתי מועד המסירה?")
    qw = d.textlength(q, font=bf)
    bx1 = cx1 - 32 * S
    by = cy0 + 146 * S
    d.rounded_rectangle((bx1 - qw - 44 * S, by, bx1, by + 58 * S), radius=29 * S, fill=PRIMARY)
    d.text((bx1 - 22 * S - qw, by + 11 * S), q, font=bf, fill="white")

    # Bot bubble (gray, left side) with a citation pill
    a1 = he('מועד המסירה של הדירה הוא')
    a2 = he('30 בספטמבר 2028.')
    ax0 = cx0 + 32 * S
    ay = by + 88 * S
    aw = max(d.textlength(a1, font=bf), d.textlength(a2, font=bf))
    d.rounded_rectangle((ax0, ay, ax0 + aw + 44 * S, ay + 150 * S), radius=29 * S, fill=BUBBLE)
    text_right(d, int(ax0 + aw + 22 * S), ay + 14 * S, a1, bf, INK)
    text_right(d, int(ax0 + aw + 22 * S), ay + 50 * S, a2, bf, INK)
    cf = font(SEMI, 19)
    cite = "sale_ganei_haprahim §5"
    cw = d.textlength(cite, font=cf)
    px1 = ax0 + aw + 22 * S
    d.rounded_rectangle((px1 - cw - 28 * S, ay + 98 * S, px1, ay + 132 * S), radius=17 * S, fill="white")
    d.text((px1 - 14 * S - cw, ay + 102 * S), cite, font=cf, fill=PRIMARY)

    return img.resize((1200, 630), Image.LANCZOS)


def main() -> None:
    og_card().save(STATIC / "og.png", optimize=True)
    for size, name in ((180, "apple-touch-icon.png"), (512, "icon-512.png"), (32, "favicon-32.png")):
        icon = logo(size)
        if name == "apple-touch-icon.png":  # iOS rounds the corners itself: give it a full square
            sq = vertical_gradient(size, size, BLUE_TOP, BLUE_BOTTOM).convert("RGBA")
            sq.alpha_composite(icon)
            icon = sq
        icon.save(STATIC / name, optimize=True)
    print("wrote og.png and icons to", STATIC)


if __name__ == "__main__":
    main()
