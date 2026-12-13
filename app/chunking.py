"""Split a Markdown document into one chunk per numbered section.

Expected format:
    # Title
    <!-- type: lease -->
    ## 1. Section heading
    ...
Each chunk starts with a contextual header (document title + section), so the
chunk still makes sense on its own when it is retrieved without its neighbors.
"""
import re
from dataclasses import dataclass

TITLE_RE = re.compile(r"^#\s+(.+)$")
TYPE_RE = re.compile(r"<!--\s*type:\s*(\w+)\s*-->")
SECTION_RE = re.compile(r"^##\s+(\d+)\.\s*(.+)$")


@dataclass
class Chunk:
    section: int
    heading: str
    body: str
    content: str  # header + body: this is what we embed and show


@dataclass
class ParsedDoc:
    doc_id: str
    title: str
    doc_type: str
    chunks: list[Chunk]


def make_header(title: str, section: int, heading: str, language: str = "he") -> str:
    word = "Section" if language == "en" else "סעיף"
    return f"[{title} | {word} {section}. {heading}]"


# --- Generic chunking for uploaded documents -----------------------------------
# Uploaded files have no fixed format, so: find section headings (Hebrew or English),
# merge tiny sections, split huge ones. No structure at all -> paragraph windows.
HEADING_PATTERNS = [
    re.compile(r"^#{1,3}\s+(?P<h>.+)$"),
    re.compile(r"^(?:סעיף|פרק|Section|SECTION|Article|ARTICLE)\s+\d+[.:)]?\s*(?P<h>.{0,80})$"),
    re.compile(r"^\d{1,2}[.)]\s+(?P<h>[^\d].{0,80})$"),
    re.compile(r"^(?P<h>[A-Z][A-Z0-9 &/,'\-]{3,60})$"),  # ALL CAPS heading line
]
MIN_CHUNK_TOKENS = 60
MAX_CHUNK_TOKENS = 450
MIN_HEADINGS = 3


def _heading(line: str) -> str | None:
    line = line.strip().rstrip(":")
    if not line or len(line) > 90:
        return None
    for rx in HEADING_PATTERNS:
        m = rx.match(line)
        if m:
            return (m.group("h") or line).strip(" .:-") or line
    return None


def _split_big(text: str, count) -> list[str]:
    """Split by paragraphs, then by sentences, into pieces under MAX_CHUNK_TOKENS."""
    pieces, cur = [], ""
    units = [p for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    expanded = []
    for u in units:
        if count(u) > MAX_CHUNK_TOKENS:
            expanded.extend(s for s in re.split(r"(?<=[.!?;])\s+", u) if s.strip())
        else:
            expanded.append(u)
    for u in expanded:
        candidate = f"{cur}\n{u}".strip()
        if cur and count(candidate) > MAX_CHUNK_TOKENS:
            pieces.append(cur)
            cur = u
        else:
            cur = candidate
    if cur:
        pieces.append(cur)
    return pieces


def chunk_text(title: str, text: str, language: str = "he") -> tuple[list[Chunk], str]:
    """Returns (chunks, strategy) where strategy is 'sections' or 'paragraphs'."""
    from app.tokens import count_tokens as count

    blocks: list[list] = []  # [heading, lines]
    preamble_name = "Preamble" if language == "en" else "פתיח"
    current = [preamble_name, []]
    headings = 0
    for line in text.splitlines():
        h = _heading(line)
        if h:
            headings += 1
            if current[1] or current[0] != preamble_name:
                blocks.append(current)
            # The heading line stays in the body: numbered clauses often carry content.
            current = [h, [line]]
        else:
            current[1].append(line)
    blocks.append(current)

    if headings >= MIN_HEADINGS:
        strategy = "sections"
        sections = [(h, "\n".join(l for l in lines if l.strip()).strip()) for h, lines in blocks]
        sections = [(h, b) for h, b in sections if b]
        # Merge tiny sections into the next one (keeps both headings).
        merged: list[tuple[str, str]] = []
        carry = None
        for h, b in sections:
            if carry:  # bodies already start with their heading line
                h, b = f"{carry[0]} / {h}", f"{carry[1]}\n{b}"
                carry = None
            if count(b) < MIN_CHUNK_TOKENS:
                carry = (h, b)
            else:
                merged.append((h, b))
        if carry:
            if merged:
                h, b = merged.pop()
                merged.append((f"{h} / {carry[0]}", f"{b}\n{carry[1]}"))
            else:
                merged.append(carry)
        parts = []
        for h, b in merged:
            pieces = _split_big(b, count)
            for i, p in enumerate(pieces):
                parts.append((h if len(pieces) == 1 else f"{h} ({i + 1}/{len(pieces)})", p))
    else:
        strategy = "paragraphs"
        part_word = "Part" if language == "en" else "חלק"
        parts = [(f"{part_word} {i + 1}", p) for i, p in enumerate(_split_big(text, count))]

    chunks = []
    for i, (h, body) in enumerate(parts, start=1):
        h = h[:80]
        chunks.append(Chunk(i, h, body, f"{make_header(title, i, h, language)}\n{body}"))
    return chunks, strategy


def parse_document(doc_id: str, text: str) -> ParsedDoc:
    lines = text.splitlines()
    title_match = TITLE_RE.match(lines[0].strip()) if lines else None
    title = title_match.group(1).strip() if title_match else doc_id
    type_match = TYPE_RE.search(text)
    doc_type = type_match.group(1) if type_match else "other"

    chunks: list[Chunk] = []
    current: tuple[int, str] | None = None
    body: list[str] = []

    def flush():
        if current is None:
            return
        body_text = "\n".join(l for l in body if l.strip()).strip()
        sec, heading = current
        chunks.append(Chunk(sec, heading, body_text, f"{make_header(title, sec, heading)}\n{body_text}"))

    for line in lines[1:]:
        m = SECTION_RE.match(line.strip())
        if m:
            flush()
            current = (int(m.group(1)), m.group(2).strip())
            body = []
        elif current is not None:  # text before the first section (disclaimer) is skipped
            body.append(line)
    flush()
    return ParsedDoc(doc_id, title, doc_type, chunks)
