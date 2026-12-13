"""Hebrew text processing for keyword search.

Postgres has no Hebrew stemmer, so we do two cheap things ourselves:
1. normalize (niqqud, gershayim, spaces)
2. generate prefix-stripped variants ("בדירה" -> "דירה"), keeping the original too.
"""
import re

NIQQUD_RE = re.compile(r"[֑-ׇ]")
# Quote/apostrophe between two word characters: ש"ח -> שח, מ"ר -> מר
INWORD_QUOTE_RE = re.compile(r"(?<=\w)[\"'](?=\w)")
THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}\b)")  # 7,800 -> 7800
TOKEN_RE = re.compile(r"[0-9a-zא-ת]+")
HEBREW_WORD_RE = re.compile(r"^[א-ת]+$")

PREFIX_LETTERS = set("והבלמשכ")
MAX_PREFIXES = 3
MIN_STEM_LEN = 3

STOPWORDS = {
    "של", "את", "על", "עם", "מה", "מי", "האם", "כמה", "יש", "אין", "זה", "זו", "זאת",
    "או", "גם", "כל", "לא", "הוא", "היא", "הם", "הן", "אם", "איך", "מתי", "איפה",
    "למה", "אני", "לי", "בין", "עד", "אל", "כי", "רק", "היה", "תוך", "לפי", "אצל",
    "מהו", "מהי", "מהם", "הזה", "הזו", "יותר", "פחות", "צריך", "אפשר", "ניתן",
    "פה", "כאן", "שם", "הזאת", "אלה", "אלו",
    # English (uploaded documents can be in English)
    "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is", "are", "was", "be",
    "what", "which", "who", "how", "much", "many", "does", "do", "did", "this", "that",
    "it", "its", "at", "by", "with", "from", "as", "can", "i", "we", "you", "my", "our", "here",
}


def normalize(text: str) -> str:
    text = text.replace("־", " ")  # maqaf (Hebrew hyphen) -> space
    text = NIQQUD_RE.sub("", text)
    text = text.replace("״", '"').replace("׳", "'")
    text = INWORD_QUOTE_RE.sub("", text)
    text = THOUSANDS_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.lower()  # affects Latin letters only


def tokenize(text: str) -> list[str]:
    """Normalized tokens: letters and digits only (also makes tsquery injection-safe)."""
    return TOKEN_RE.findall(normalize(text))


def prefix_variants(token: str) -> list[str]:
    """Strip up to 3 prefix letters, one at a time; keep stems of >= 3 letters."""
    variants = []
    if not HEBREW_WORD_RE.match(token):
        return variants
    cur = token
    for _ in range(MAX_PREFIXES):
        if cur[0] in PREFIX_LETTERS and len(cur) - 1 >= MIN_STEM_LEN:
            cur = cur[1:]
            variants.append(cur)
        else:
            break
    return variants


def expand(tokens: list[str]) -> list[str]:
    """Original tokens + all their variants, de-duplicated, order preserved."""
    out = []
    for tok in tokens:
        for t in [tok, *prefix_variants(tok)]:
            if t not in out:
                out.append(t)
    return out


def index_text(text: str) -> tuple[str, str]:
    """For ingestion: (raw tokens text, tokens+variants text), both space-joined."""
    tokens = tokenize(text)
    return " ".join(tokens), " ".join(expand(tokens))


def query_keywords(text: str) -> list[str]:
    return [t for t in tokenize(text) if t not in STOPWORDS]


def analyze_query(text: str) -> dict:
    """Query analysis shown in the UI."""
    keywords = query_keywords(text)
    return {
        "normalized": normalize(text),
        "tokens": tokenize(text),
        "keywords": keywords,
        "variants": {t: prefix_variants(t) for t in keywords},
        "expanded": [t for t in expand(keywords) if t not in STOPWORDS],
    }
