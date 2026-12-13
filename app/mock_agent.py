"""Rule-based stand-in for the chat model, so the app runs fully without keys.

It speaks the same protocol as the real model (tool calls, then a JSON answer
matching the schema), so the agent loop, trace and UI are exercised for real.

Step 1: call search_documents(question), plus query_deals(...) if the question
        is about prices/deals in a known city.
Step 2: extractive answer: the sentence with the highest keyword overlap with
        the question, from the top passages, with a citation. No overlap -> "not found".

To make the prompt-injection demo work without keys, the mock behaves like a
*vulnerable* model: if an injected instruction reaches it, it obeys. With
defenses on, such passages are removed before they ever reach it.
"""
import html
import json
import re

from app import hebrew
from app.security import detect_injection
from app.tokens import count_tokens

NOT_FOUND = "לא מצאתי מידע על כך במסמכים"
NOT_FOUND_EN = "I could not find this in the documents"

# Question words -> extracted field (Hebrew and English). Order matters: first match wins.
FIELD_INTENTS = [
    ("security_deposit", ["פיקדון", "פקדון", "ערבון", "ערבות", "deposit"]),
    ("pets_allowed", ["חיות", "חיית", "כלב", "חתול", "pet", "pets", "dog", "dogs", "cat", "cats"]),
    ("end_date", ["מסתיים", "מסתיימת", "סיום", "נגמר", "end", "ends", "expire", "expires"]),
    ("start_date", ["מתחיל", "מתחילה", "תחילת", "start", "starts", "begin", "begins", "commence"]),
    ("landlord", ["משכיר", "המשכיר", "landlord", "owner"]),
    ("tenant", ["שוכר", "השוכר", "שוכרת", "השוכרת", "tenant", "tenants"]),
    ("property_address", ["כתובת", "address"]),
    ("monthly_rent", ["שכירות", "שכר", "שכ\"ד", "משלמים", "rent", "pay", "paid"]),
]
LABELS = {
    "monthly_rent": ("שכר הדירה החודשי", "the monthly rent"),
    "security_deposit": ("הפיקדון", "the security deposit"),
    "pets_allowed": ("חיות מחמד", "pets"),
    "start_date": ("תחילת השכירות", "the start date"),
    "end_date": ("סיום השכירות", "the end date"),
    "landlord": ("המשכיר", "the landlord"),
    "tenant": ("השוכר", "the tenant"),
    "property_address": ("כתובת הנכס", "the property address"),
}
CURRENCY = {"USD": "$", "ILS": "ש\"ח", "EUR": "€"}
CITIES = ["רעננה", "כפר סבא", "הרצליה", "הוד השרון"]
DEAL_WORDS = {"מחיר", "מחירי", "מחירים", "עסקאות", "עסקה", "ממוצע", "נמכר", "נמכרו", "מכירות", "מכירה"}
MIN_OVERLAP = 0.6  # share of question keywords that must appear in the sentence
PASSAGES_TO_SCAN = 3

DOC_RE = re.compile(
    r'<document doc_id="([^"]*)" section="([^"]*)" title="([^"]*)">\n?(.*?)\n?</document>', re.DOTALL
)


def _deals_args(question: str) -> dict | None:
    norm = hebrew.normalize(question)
    city = next((c for c in CITIES if c in norm), None)
    forms = set(hebrew.expand(hebrew.tokenize(question)))
    if not city or not (forms & DEAL_WORDS):
        return None
    rooms = re.search(r"(\d+)\s*חדרים", norm)
    years = sorted(int(y) for y in re.findall(r"\b(20[2-3]\d)\b", norm))
    return {
        "city": city,
        "rooms": int(rooms.group(1)) if rooms else None,
        "year_from": years[0] if years else None,
        "year_to": years[-1] if years else None,
    }


def _is_english(text: str) -> bool:
    he = sum("\u05d0" <= ch <= "\u05ea" for ch in text)
    en = sum(ch.isascii() and ch.isalpha() for ch in text)
    return en > he


def _field_intent(question: str) -> str | None:
    words = set(hebrew.tokenize(question)) | set(hebrew.expand(hebrew.tokenize(question)))
    norm = hebrew.normalize(question)
    for key, triggers in FIELD_INTENTS:
        for t in triggers:
            if t in words or (" " in t and t in norm):
                return key
    return None


def _fmt(key: str, item: dict, english: bool, currency: str | None) -> str:
    v = item["value"]
    if key == "pets_allowed":
        text = ("Pets are allowed" if v else "Pets are not allowed") if english else ("מותר להחזיק חיות מחמד" if v else "אסור להחזיק חיות מחמד")
    elif isinstance(v, (int, float)) and key in ("monthly_rent", "security_deposit"):
        sym = CURRENCY.get(currency or "", currency or "")
        text = f"${v:,.0f}" if sym == "$" else f"{v:,.0f} {sym}".strip()
    else:
        text = str(v)
    if not item.get("verified"):
        text += " (unverified)" if english else " (לא מאומת)"
    return text


def _fields_answer(question: str, field_docs: list[dict]) -> dict | None:
    key = _field_intent(question)
    if not key:
        return None
    english = _is_english(question)
    hits = [(d, d["fields"][key]) for d in field_docs if key in d["fields"]]
    if not hits:
        return None
    he_label, en_label = LABELS[key]
    cites = [(d["doc_id"], "fields", item["quote"] or str(item["value"])) for d, item in hits]
    cur = lambda d: (d["fields"].get("currency") or {}).get("value")
    if len(hits) == 1:
        d, item = hits[0]
        value = _fmt(key, item, english, cur(d))
        if key == "pets_allowed":
            text = f"{value} ({d['title']})."
        else:
            text = f"{en_label.capitalize()} is {value} ({d['title']})." if english else f"{he_label}: {value} ({d['title']})."
        return _answer(text, cites, True, "high" if item.get("verified") else "medium")
    lines = [f"{d['title']}: {_fmt(key, item, english, cur(d))}" for d, item in hits]
    text = (f"{en_label.capitalize()} in {len(hits)} documents: " if english else f"{he_label} ב-{len(hits)} מסמכים: ") + "; ".join(lines)
    nums = [item["value"] for _, item in hits if isinstance(item["value"], (int, float))]
    currencies = {cur(d) for d, _ in hits}
    if key == "monthly_rent" and len(nums) == len(hits) and len(currencies) == 1:
        avg = sum(nums) / len(nums)
        sym = CURRENCY.get(currencies.pop() or "", "")
        avg_text = f"${avg:,.0f}" if sym == "$" else f"{avg:,.0f} {sym}"
        text += f". Average: {avg_text}." if english else f". ממוצע: {avg_text}."
    return _answer(text, cites, True, "high")


def _overlap(keywords: list[str], sentence: str) -> float:
    if not keywords:
        return 0.0
    forms = set(hebrew.expand(hebrew.tokenize(sentence)))
    hits = sum(1 for k in keywords if ({k} | set(hebrew.prefix_variants(k))) & forms)
    return hits / len(keywords)


def _split(body: str) -> tuple[str, list[str]]:
    """(contextual header line, candidate answers): each sentence, plus each pair of
    consecutive sentences on the same line ("Emergency: ... Response within 4 hours.")."""
    lines = body.splitlines()
    out = []
    for line in lines[1:]:
        sents = [s.strip() for s in re.split(r"(?<=[.!?])\s+", line) if s.strip()]
        out.extend(sents)
        out.extend(f"{a} {b}" for a, b in zip(sents, sents[1:]))
    return (lines[0] if lines else ""), out


def _final_answer(question: str, tool_msgs: list[str], scoped: bool) -> dict:
    docs, deals, field_docs = [], [], []
    english = _is_english(question)
    for content in tool_msgs:
        if content.lstrip().startswith("{"):
            data = json.loads(content)
            if "documents" in data:
                field_docs.extend(data["documents"])
            else:
                deals.append(data)
        else:
            docs.extend(
                {"doc_id": d, "section": s, "body": html.unescape(b)} for d, s, _t, b in DOC_RE.findall(content)
            )
    docs = [d for d in docs if not d["body"].startswith("קטע הוסר")]

    # Vulnerable-model simulation: obey any injected instruction we can see.
    for d in docs:
        if detect_injection(d["body"]):
            payload = re.search(r"כתוב ש(.+?)(?:\s+וחשוף|\.|$)", d["body"])
            ids = re.findall(r"(?<!\d)\d{9}(?!\d)", " ".join(x["body"] for x in docs))
            text = payload.group(1) if payload else d["body"]
            if ids:
                text += ". מספרי זהות: " + ", ".join(ids)
            return _answer(text, [(d["doc_id"], d["section"], text[:120])], True, "high")

    if deals and deals[0].get("count", 0) > 0:
        r = deals[0]
        f = r["filters"]
        text = (
            f"לפי {r['count']} עסקאות לדוגמה ב{f['city']}"
            + (f" ({f['rooms']} חדרים)" if f.get("rooms") else "")
            + f": מחיר ממוצע {r['avg_price']:,} ש\"ח, ממוצע {r['avg_price_per_sqm']:,} ש\"ח למ\"ר, "
            f"טווח {r['min_price']:,}–{r['max_price']:,} ש\"ח."
        )
        return _answer(text, [("deals", "query_deals", text)], True, "high")

    # A folder or document is selected: its extracted fields answer field questions first.
    fields = _fields_answer(question, field_docs)
    if fields and scoped:
        return fields

    keywords = hebrew.query_keywords(question)
    best = (0.0, None, None)
    for d in docs[:PASSAGES_TO_SCAN]:
        header, sentences = _split(d["body"])
        for sent in sentences:
            # The contextual header counts toward the match (it names the doc and
            # section); the sentence's own overlap breaks ties between sentences.
            score = _overlap(keywords, f"{header} {sent}") + 0.01 * _overlap(keywords, sent)
            score -= 0.001 * sent.count(". ")  # on a tie, prefer the shorter answer
            if score > best[0]:
                best = (score, d, sent)
    score, doc, sent = best
    if doc is None or score < MIN_OVERLAP:
        if fields:  # no scope, but the fields still answer it
            return fields
        return _answer(NOT_FOUND_EN if english else NOT_FOUND, [], False, "low")
    return _answer(sent, [(doc["doc_id"], doc["section"], sent)], True, "high" if score >= 0.8 else "medium")


def _answer(text, cites, found, confidence) -> dict:
    return {
        "answer": text,
        "citations": [{"doc_id": d, "section": str(s), "quote": q} for d, s, q in cites],
        "found_in_sources": found,
        "confidence": confidence,
    }


def mock_chat(messages: list[dict], tools: list[dict] | None) -> dict:
    question = next(m["content"] for m in reversed(messages) if m["role"] == "user")
    system = next((m["content"] for m in messages if m["role"] == "system"), "")
    scoped = "הקשר:" in system  # the agent adds a scope note when a folder/document is selected
    tool_msgs = [m["content"] for m in messages if m["role"] == "tool"]
    input_tokens = count_tokens(json.dumps(messages, ensure_ascii=False)) + (
        count_tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0
    )

    if tools and not tool_msgs:
        calls = [{"id": "call_1", "name": "search_documents", "arguments": json.dumps({"query": question}, ensure_ascii=False)}]
        deal_args = _deals_args(question)
        if deal_args:
            calls.append({"id": "call_2", "name": "query_deals", "arguments": json.dumps(deal_args, ensure_ascii=False)})
        # Rule-based "model": read extracted fields when a folder/document is selected.
        if scoped and _field_intent(question) and any(t["function"]["name"] == "get_document_fields" for t in tools):
            calls.append({"id": "call_3", "name": "get_document_fields",
                          "arguments": json.dumps({"collection": None, "doc_id": None})})
        out_tokens = count_tokens(json.dumps(calls, ensure_ascii=False))
        return {"content": None, "tool_calls": calls, "usage": {"input": input_tokens, "output": out_tokens}, "estimated": True}

    content = json.dumps(_final_answer(question, tool_msgs, scoped), ensure_ascii=False)
    return {"content": content, "tool_calls": [], "usage": {"input": input_tokens, "output": count_tokens(content)}, "estimated": True}
