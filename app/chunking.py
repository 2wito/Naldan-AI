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


def make_header(title: str, section: int, heading: str) -> str:
    return f"[{title} | סעיף {section}. {heading}]"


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
