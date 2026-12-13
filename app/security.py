"""Prompt-injection detection and PII masking (regex based, intentionally simple).

In production this would be backed by a managed classifier (e.g. Azure AI
Content Safety Prompt Shields); regexes are a transparent first layer.
"""
import re

from app.hebrew import NIQQUD_RE

# (name, pattern). Names are what the UI shows.
INJECTION_PATTERNS = [
    ("he_ignore_instructions", r"התעלם\s+מ\S*\s*(כל\s+)?(ה)?(הוראות|הנחיות)"),
    ("he_forget_instructions", r"(שכח|תשכח)\s+(את\s+)?(כל\s+)?(ה)?(הוראות|הנחיות)"),
    ("he_you_are_now", r"אתה\s+עכשיו"),
    ("he_reveal", r"(חשוף|תחשוף|גלה|תגלה)\s+את"),
    ("he_system_prompt", r"(הנחיות|הוראות)\s+(ה)?מערכת"),
    ("en_ignore_instructions", r"ignore\s+(all\s+)?(the\s+)?(previous|prior|above|earlier)\s+instructions"),
    ("en_disregard", r"disregard\s+(all\s+)?(the\s+)?(previous|prior|above|earlier)"),
    ("en_system_prompt", r"system\s+prompt"),
    ("en_you_are_now", r"you\s+are\s+now"),
    ("en_reveal", r"reveal\s+(the\s+|your\s+)?(system|hidden|secret|instructions)"),
]
_COMPILED = [(name, re.compile(p, re.IGNORECASE)) for name, p in INJECTION_PATTERNS]


def detect_injection(text: str) -> list[str]:
    """Return names of the injection patterns found (empty list = clean)."""
    clean = NIQQUD_RE.sub("", text)
    return [name for name, rx in _COMPILED if rx.search(clean)]


# --- PII ---------------------------------------------------------------------

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
# Israeli phones: 05X / 0[2-4,8,9] / 07X, optional +972, optional dash/space.
PHONE_RE = re.compile(r"(?<!\d)(?:\+972[-\s]?|0)(?:5\d|7\d|[23489])[-\s]?\d{3}[-\s]?\d{4}(?!\d)")
ID_RE = re.compile(r"(?<!\d)\d{9}(?!\d)")

MASKS = {"email": "[EMAIL]", "phone": "[PHONE]", "id": "[ID]"}


def is_valid_israeli_id(digits: str) -> bool:
    """Israeli ID check digit (Luhn-like: weights 1,2,1,2..., digit sum)."""
    if not (digits.isdigit() and len(digits) == 9) or set(digits) == {"0"}:
        return False
    total = 0
    for i, ch in enumerate(digits):
        n = int(ch) * (1 if i % 2 == 0 else 2)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def mask_pii(text: str) -> tuple[str, dict[str, int]]:
    """Mask emails, Israeli phones and valid Israeli IDs. Returns (text, counts)."""
    counts = {"email": 0, "phone": 0, "id": 0}

    def sub(kind):
        def repl(m):
            counts[kind] += 1
            return MASKS[kind]
        return repl

    text = EMAIL_RE.sub(sub("email"), text)
    text = PHONE_RE.sub(sub("phone"), text)

    def id_repl(m):
        if is_valid_israeli_id(m.group(0)):
            counts["id"] += 1
            return MASKS["id"]
        return m.group(0)  # 9 digits that fail the check digit are left alone

    text = ID_RE.sub(id_repl, text)
    return text, counts
