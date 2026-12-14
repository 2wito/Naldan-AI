"""Rule-based stand-in for the chat model, so the app runs fully without keys.

It speaks the same protocol as the real model (tool calls, then a JSON answer
matching the schema), so the agent loop, trace and UI are exercised for real.

Step 1: call search_documents(question), plus query_deals(...) if the question
        is about prices/deals in a known city.
Index-linkage questions ("כמה משלמים היום אחרי הצמדה?"): step 1 also searches for the
        lease term, step 2 reads the rent and start date from the passages and calls
        index_amount (live CBS data), step 3 explains the calculation.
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
CITIES = ["רעננה", "הרצליה", "תל אביב"]
DEAL_WORDS = {"מחיר", "מחירי", "מחירים", "עסקאות", "עסקה", "ממוצע", "נמכר", "נמכרו", "מכירות", "מכירה"}
INDEX_WORDS = {"מדד", "הצמדה", "צמוד", "צמודים", "מוצמד", "מוצמדים", "index", "indexed", "indexation", "cpi", "inflation"}
HE_MONTHS = {"ינואר": 1, "פברואר": 2, "מרץ": 3, "מרס": 3, "אפריל": 4, "מאי": 5, "יוני": 6, "יולי": 7,
             "אוגוסט": 8, "ספטמבר": 9, "אוקטובר": 10, "נובמבר": 11, "דצמבר": 12}
EN_MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                          "september", "october", "november", "december"], 1)}
RENT_RE = re.compile(r'(?:דמי השכירות|שכר הדירה|התמורה)[^.\n]*?(\d{1,3}(?:,\d{3})+|\d{4,})\s*ש"ח')
LINKED_PCT_RE = re.compile(r"(\d{1,3})%\s*מה(?:תמורה|מחיר|סכום)\s*צמוד")
SIGNED_RE = re.compile(r"נחתם\s+ביום\s+([^.\n]+)")
NOT_LINKED_RE = re.compile(r"אינם צמודים|לא צמודים|אינו צמוד|אינה צמודה|not (?:be )?(?:linked|indexed)", re.IGNORECASE)
HE_DATE_RE = re.compile(r"(\d{1,2})\s*ב?(" + "|".join(HE_MONTHS) + r")\s*(20\d\d)")
NUM_DATE_RE = re.compile(r"\b(\d{1,2})[./](\d{1,2})[./](20\d\d)\b")
EN_DATE_RE = re.compile(r"\b(" + "|".join(EN_MONTHS) + r")\s+(\d{1,2}),?\s+(20\d\d)", re.IGNORECASE)
WEB_WORDS = {"ממוצע", "ממוצעת", "מחיר", "מחירי", "מחירים", "מטר", "למטר", "מ\"ר", "למ\"ר", "שכונה", "שכונת", "שוק",
             "average", "price", "prices", "market", "neighborhood", "sqm"}
WEB_RE = re.compile(r'<web_result url="([^"]*)" title="([^"]*)">\n?(.*?)\n?</web_result>', re.DOTALL)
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


def _index_intent(question: str) -> bool:
    words = set(hebrew.tokenize(question.lower())) | set(hebrew.expand(hebrew.tokenize(question)))
    return bool(words & INDEX_WORDS)


def _find_date(text: str) -> str | None:
    """First date in the text as YYYY-MM-DD (Hebrew month names, dd/mm/yyyy, or English)."""
    found = []
    for m in HE_DATE_RE.finditer(text):
        found.append((m.start(), int(m.group(3)), HE_MONTHS[m.group(2)], int(m.group(1))))
    for m in NUM_DATE_RE.finditer(text):
        found.append((m.start(), int(m.group(3)), int(m.group(2)), int(m.group(1))))
    for m in EN_DATE_RE.finditer(text):
        found.append((m.start(), int(m.group(3)), EN_MONTHS[m.group(1).lower()], int(m.group(2))))
    for _, y, mo, d in sorted(found):
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    return None


def _linkage_facts(docs: list[dict]) -> dict | None:
    """Amount (rent or price), linkage, index and base date of the first retrieved contract that states one."""
    for d in docs:
        m = RENT_RE.search(d["body"])
        if not m:
            continue
        same = [x for x in docs if x["doc_id"] == d["doc_id"]]
        text = " ".join(x["body"] for x in same)
        pct = LINKED_PCT_RE.search(text)
        facts = {"doc": d, "amount": float(m.group(1).replace(",", "")), "rent_quote": m.group(0),
                 "is_price": m.group(0).startswith("התמורה"),
                 "index": "construction" if "תשומות הבנייה" in text else "cpi",
                 "linked_pct": float(pct.group(1)) if pct else None, "pct_quote": pct.group(0) if pct else None,
                 "linked": bool(pct) or not any(NOT_LINKED_RE.search(x["body"]) for x in same), "date": None}
        # Base date: the signing date if the contract states one, else the first date (the lease start).
        for x in same:
            signed = SIGNED_RE.search(x["body"])
            date = _find_date(signed.group(0)) if signed else None
            if date:
                facts["date"], facts["date_doc"], facts["signed"] = date, x, True
                break
        if not facts["date"]:
            for x in same:
                date = _find_date(x["body"].split("\n", 1)[-1])
                if date:
                    facts["date"], facts["date_doc"], facts["signed"] = date, x, False
                    break
        return facts
    return None


def _section_of(docs: list[dict], doc_id: str, text: str) -> str | None:
    return next((x["section"] for x in docs if x["doc_id"] == doc_id and text in x["body"]), None)


def _parse_docs(tool_msgs: list[str]) -> list[dict]:
    docs = []
    for content in tool_msgs:
        if not content.lstrip().startswith("{"):
            docs.extend({"doc_id": d, "section": s, "body": html.unescape(b)} for d, s, _t, b in DOC_RE.findall(content))
    return [d for d in docs if not d["body"].startswith("קטע הוסר")]


def _index_answer(question: str, docs: list[dict], result: dict) -> dict:
    english = _is_english(question)
    facts = _linkage_facts(docs)
    if "error" in result:
        text = (f"I could not link the amount to the CPI: {result['error']}" if english
                else f"לא הצלחתי להצמיד את הסכום למדד: {result['error']}")
        cites = [(facts["doc"]["doc_id"], facts["doc"]["section"], facts["rent_quote"])] if facts else []
        return _answer(text, cites, bool(cites), "low")
    b, t = result["base_index"], result["target_index"]
    index_he = result.get("index_name") or "מדד המחירים לצרכן"
    what_he = "מחיר הדירה" if facts and facts.get("is_price") else "שכר הדירה"
    pct = result.get("linked_pct", 100)
    basis_he = "תאריך החתימה" if facts and facts.get("signed") else "תחילת השכירות, כי תאריך החתימה לא מופיע"
    if english:
        text = (f"The contract amount is {result['amount']:,.0f} ILS, linked to {result.get('index_name', 'the CPI')}"
                f"{f' ({pct:g}% of it)' if pct != 100 else ''}. Live CBS data: base index {b['month']} = {b['value']}, "
                f"latest index {t['month']} = {t['value']} (change {result['change_pct']}%). "
                f"Amount after indexation: {result['indexed_amount']:,.0f} ILS. Base date: {result['base_date']}.")
    else:
        share = f", כאשר {pct:g}% ממנו צמודים" if pct != 100 else ""
        text = (f"{what_he} בחוזה הוא {result['amount']:,.0f} ש\"ח, צמוד ל{index_he}{share}.\n"
                f"לפי נתון חי מהלמ\"ס: מדד הבסיס ({b['month']}) הוא {b['value']}, והמדד האחרון ({t['month']}) הוא {t['value']}, "
                f"שינוי של {result['change_pct']}%.\n"
                f"הפרשי הצמדה: {result.get('indexation_differential', 0):,.0f} ש\"ח. {what_he} אחרי הצמדה: {result['indexed_amount']:,.0f} ש\"ח.\n"
                f"תאריך הבסיס: {basis_he} ({result['base_date']}).")
    cites = []
    if facts:
        cites.append((facts["doc"]["doc_id"], facts["doc"]["section"], facts["rent_quote"]))
        if facts.get("pct_quote"):
            cites.append((facts["doc"]["doc_id"], _section_of(docs, facts["doc"]["doc_id"], facts["pct_quote"]) or facts["doc"]["section"], facts["pct_quote"]))
        if facts.get("date_doc") and facts["date_doc"]["section"] != facts["doc"]["section"]:
            cites.append((facts["date_doc"]["doc_id"], facts["date_doc"]["section"], facts["date_doc"]["body"].split("\n", 1)[-1][:120]))
    cites.append(("cpi", "index_amount", f"{b['month']}: {b['value']} → {t['month']}: {t['value']} ({result['change_pct']}%)"))
    return _answer(text, cites, True, "high")


def _web_intent(question: str) -> bool:
    words = set(hebrew.tokenize(question.lower())) | set(hebrew.expand(hebrew.tokenize(question)))
    return bool(words & WEB_WORDS)


def _web_answer(question: str, tool_msgs: list[str]) -> dict | None:
    """Extractive answer from web results: the best-matching sentence, cited by its URL."""
    results = [(html.unescape(u), html.unescape(t), html.unescape(b)) for m in tool_msgs for u, t, b in WEB_RE.findall(m)]
    results = [r for r in results if not r[2].startswith("קטע הוסר")]
    keywords = hebrew.query_keywords(question)
    best = (0.0, None, None)
    for url, title, body in results:
        for sent in [x.strip() for x in re.split(r"(?<=[.!?])\s+", body) if x.strip()]:
            score = _overlap(keywords, f"{title} {sent}") + 0.01 * _overlap(keywords, sent)
            if score > best[0]:
                best = (score, url, sent)
    score, url, sent = best
    if not url or score < 0.5:
        return None
    english = _is_english(question)
    host = re.sub(r"^www\.", "", re.sub(r"^https?://([^/]+).*", r"\1", url))
    text = (f"According to a web source ({host}): {sent} This is web information, not an official figure, and it changes."
            if english else f"לפי מקור באינטרנט ({host}): {sent} זה מידע מהאינטרנט, לא נתון רשמי, והוא משתנה.")
    return _answer(text, [("web", url, sent[:200])], True, "medium")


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


COMPARE_WORDS = ("תשווה", "השווה", "השוואה", "ההבדל", "הבדלים", "compare", "difference")
COMPARE_TOPICS = [("עיר וכתובת", ("רחוב", "כתובת", "עיר")), ("מחיר או שכר דירה", ("ש\"ח", "₪", "דמי שכירות", "מחיר", "תמורה")),
                  ("פיקדון או ערבות", ("פיקדון", "ערבות", "בטוחה")), ("תקופה", ("תקופת", "חודשים", "שנים", "החל מ"))]


def _compare_answer(question: str, tool_msgs: list[str], system: str) -> dict | None:
    """Rule-based stand-in for a comparison: per topic, the first sentence in each document that names it.
    Good enough to exercise the table end to end without keys; the real model reads and summarizes."""
    if not any(w in question.lower() for w in COMPARE_WORDS):
        return None
    ids = re.findall(r"doc_id=([\w-]+)\)", system.split("הקשר:", 1)[-1])
    docs = _parse_docs(tool_msgs)
    by_doc = {i: [d for d in docs if d["doc_id"] == i] for i in ids}
    if len([i for i in ids if by_doc[i]]) < 2:
        return None
    rows, cites = [], []
    for topic, words in COMPARE_TOPICS:
        vals = []
        for i in ids:
            hit = next(((d, s) for d in by_doc[i] for s in _split(d["body"])[1] if any(w in s for w in words)), None)
            vals.append(hit[1][:120] if hit else "לא מצוין")
            if hit:
                cites.append((i, hit[0]["section"], hit[1][:120]))
        rows.append({"topic": topic, "values": vals})
    # Titles may contain quotes themselves ('פרויקט "נוף הפארק", הרצליה'): anchor on the list separators.
    labels = re.findall(r'(?:מסמכים: |; )"(.+?)" \(doc_id=([\w-]+)\)', system)
    names = {i: t for t, i in labels}
    out = _answer("השוואה לפי הקטעים שנשלפו מכל מסמך (מודל מדומה: המשפט הראשון שמזכיר כל נושא).",
                  list(dict.fromkeys(cites)), True, "medium")
    out["comparison"] = {"columns": [{"doc_id": i, "label": names.get(i, i)} for i in ids], "rows": rows}
    return out


def _answer(text, cites, found, confidence) -> dict:
    return {
        "answer": text,
        "citations": [{"doc_id": d, "section": str(s), "quote": q} for d, s, q in cites],
        "found_in_sources": found,
        "confidence": confidence,
    }


def mock_chat(messages: list[dict], tools: list[dict] | None) -> dict:
    question = next(m["content"] for m in messages if m["role"] == "user")  # the user's question, not a later nudge
    system = next((m["content"] for m in messages if m["role"] == "system"), "")
    scoped = "הקשר:" in system  # the agent adds a scope note when a folder/document is selected
    tool_msgs = [m["content"] for m in messages if m["role"] == "tool"]
    input_tokens = count_tokens(json.dumps(messages, ensure_ascii=False)) + (
        count_tokens(json.dumps(tools, ensure_ascii=False)) if tools else 0
    )

    if tools and [t["function"]["name"] for t in tools] == ["web_search"]:
        calls = [{"id": "call_7", "name": "web_search", "arguments": json.dumps({"query": question}, ensure_ascii=False)}]
        return {"content": None, "tool_calls": calls, "usage": {"input": input_tokens, "output": 20}, "estimated": True}

    if tools and not tool_msgs:
        calls = [{"id": "call_1", "name": "search_documents", "arguments": json.dumps({"query": question}, ensure_ascii=False)}]
        if _index_intent(question) and not any(w in question for w in COMPARE_WORDS):
            keep = [w for w in hebrew.tokenize(question) if not ({w} | set(hebrew.expand([w]))) & INDEX_WORDS]
            term_query = " ".join(keep + ["תקופת השכירות החל מ"])
            calls.append({"id": "call_4", "name": "search_documents", "arguments": json.dumps({"query": term_query}, ensure_ascii=False)})
        deal_args = _deals_args(question)
        if deal_args:
            calls.append({"id": "call_2", "name": "query_deals", "arguments": json.dumps(deal_args, ensure_ascii=False)})
        if any(t["function"]["name"] == "web_search" for t in tools) and _web_intent(question) and not deal_args:
            calls.append({"id": "call_6", "name": "web_search", "arguments": json.dumps({"query": question}, ensure_ascii=False)})
        # Rule-based "model": read extracted fields when a folder/document is selected.
        if scoped and _field_intent(question) and any(t["function"]["name"] == "get_document_fields" for t in tools):
            calls.append({"id": "call_3", "name": "get_document_fields",
                          "arguments": json.dumps({"collection": None, "doc_id": None})})
        out_tokens = count_tokens(json.dumps(calls, ensure_ascii=False))
        return {"content": None, "tool_calls": calls, "usage": {"input": input_tokens, "output": out_tokens}, "estimated": True}

    called = {c["function"]["name"] for m in messages if m["role"] == "assistant" for c in m.get("tool_calls") or []}
    compared = _compare_answer(question, tool_msgs, system)
    if compared:
        content = json.dumps(compared, ensure_ascii=False)
        return {"content": content, "tool_calls": [], "usage": {"input": input_tokens, "output": count_tokens(content)}, "estimated": True}
    if _index_intent(question) and not any(w in question for w in COMPARE_WORDS):
        facts = _linkage_facts(_parse_docs(tool_msgs))
        offered = tools and any(t["function"]["name"] == "index_amount" for t in tools)
        if offered and "index_amount" not in called and facts and facts["linked"] and facts["date"]:
            args = {"amount": facts["amount"], "base_date": facts["date"], "to_date": None,
                    "index": facts["index"], "linked_pct": facts["linked_pct"]}
            calls = [{"id": "call_5", "name": "index_amount", "arguments": json.dumps(args)}]
            return {"content": None, "tool_calls": calls, "estimated": True,
                    "usage": {"input": input_tokens, "output": count_tokens(json.dumps(calls))}}
        if "index_amount" in called:
            result = json.loads(tool_msgs[-1])
            content = json.dumps(_index_answer(question, _parse_docs(tool_msgs), result), ensure_ascii=False)
            return {"content": content, "tool_calls": [], "usage": {"input": input_tokens, "output": count_tokens(content)}, "estimated": True}
        if facts and not facts["linked"]:
            english = _is_english(question)
            text = ("This contract is not linked to an index, so the amount stays " if english else "החוזה הזה לא צמוד למדד, ולכן הסכום נשאר ") + \
                   (f"{facts['amount']:,.0f} ILS." if english else f"{facts['amount']:,.0f} ש\"ח.")
            quote = next((NOT_LINKED_RE.search(x["body"]).group(0) for x in _parse_docs(tool_msgs)
                          if x["doc_id"] == facts["doc"]["doc_id"] and NOT_LINKED_RE.search(x["body"])), facts["rent_quote"])
            content = json.dumps(_answer(text, [(facts["doc"]["doc_id"], facts["doc"]["section"], quote)], True, "high"), ensure_ascii=False)
            return {"content": content, "tool_calls": [], "usage": {"input": input_tokens, "output": count_tokens(content)}, "estimated": True}

    if "web_search" in called:
        web = _web_answer(question, tool_msgs)
        final = _final_answer(question, [m for m in tool_msgs if not m.lstrip().startswith("<web_result")], scoped)
        if web and not final["found_in_sources"]:
            final = web  # the documents did not answer: use the web
        content = json.dumps(final, ensure_ascii=False)
        return {"content": content, "tool_calls": [], "usage": {"input": input_tokens, "output": count_tokens(content)}, "estimated": True}

    content = json.dumps(_final_answer(question, tool_msgs, scoped), ensure_ascii=False)
    return {"content": content, "tool_calls": [], "usage": {"input": input_tokens, "output": count_tokens(content)}, "estimated": True}
