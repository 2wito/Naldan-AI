<div align="center">

<img src="static/icon-512.png" width="88" alt="">

# Nadlan Copilot

**עוזר AI למסמכי נדל"ן בעברית ובאנגלית, עם RAG ש"רואים מבפנים"**

מעלים חוזה, נוהל או מסמך סרוק, שואלים עליו בשפה חופשית, ומקבלים תשובה עם ציטוט מהסעיף המדויק.
ליד כל תשובה מוצג מה קרה מאחוריה: אילו קטעים נשלפו ולמה, אילו כלים הסוכן הפעיל, כמה זה עלה וכמה זמן זה לקח.

[![Test and deploy](https://github.com/2wito/Naldan-AI/actions/workflows/deploy.yml/badge.svg)](https://github.com/2wito/Naldan-AI/actions/workflows/deploy.yml)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL_16-pgvector-4169E1?logo=postgresql&logoColor=white)
![Azure OpenAI](https://img.shields.io/badge/Azure_OpenAI-gpt--4.1--mini-0078D4?logo=microsoftazure&logoColor=white)
![Tests](https://img.shields.io/badge/tests-189_passing-34C759)

[**האתר החי**](https://app-nadlan-ty4aeo.azurewebsites.net) (כניסה עם חשבון Microsoft) · [הסבר מעמיק](docs/deep-dive.md) · [קבצים לנסות](upload-samples/)

</div>

<p align="center"><img src="docs/screenshots/chat.png" alt="הצ'אט: תשובה עם ציטוט, ולידה לוח Under the Hood עם הטוקנים, העלות, פירוק הזמנים וצעדי הסוכן" width="100%"></p>

> **הדגמה בלבד - כל הנתונים בדויים.** החברות, הפרויקטים, השמות, מספרי הזהות והטלפונים במסמכים הם לדוגמה.

## מה המערכת עושה

| | |
|---|---|
| **קליטת מסמכים** | PDF, Word, TXT, וגם סריקות ותמונות דרך OCR. כל קובץ נקרא, מתורגם לקטעים, מקבל embeddings ונשמר במאגר וקטורי |
| **חילוץ שדות** | ה-AI מחלץ מחיר, שכר דירה, פיקדון, תאריכים, הצמדה וצדדים. לכל שדה ציטוט, והשרת בודק שהציטוט באמת מופיע במסמך |
| **שאלות ותשובות (RAG)** | בעברית או באנגלית, על כל המסמכים, על תיקייה או על מסמכים שבחרתם. כל טענה בתשובה מגיעה עם מקור לחיץ |
| **השוואה בין חוזים** | בוחרים שניים או יותר ומקבלים טבלה: עיר, מחיר, שטח, חדרים, פיקדון, תקופה, הצמדה |
| **כלים עם נתונים חיים** | הצמדה למדד מה-API של הלמ"ס, שאילתות על טבלת עסקאות, וחיפוש באינטרנט דרך MCP (כבוי כברירת מחדל) |
| **שקיפות מלאה** | Under the Hood ליד כל תשובה, טאב השוואת חיפוש, טאב Evals וטאב לוגים |

## ארכיטקטורה

```mermaid
flowchart LR
    U(["משתמש<br/>דפדפן"]) -->|HTTPS| AUTH["Easy Auth<br/>Microsoft Entra ID"]
    AUTH --> APP

    subgraph APP["Azure App Service · FastAPI"]
        direction TB
        RL["הגבלת קצב<br/>sliding window"] --> GUARD["הגנות קלט<br/>injection · PII"]
        GUARD --> AGENT["לולאת סוכן<br/>tool calling · עד 6 צעדים"]
        AGENT --> CHECK["בדיקת ציטוטים<br/>אין מקור = אין טענה"]
        ING["קליטת מסמכים<br/>קריאה · שדות · קטעים"]
    end

    AGENT <-->|"tools + JSON schema"| AOAI["Azure OpenAI<br/>gpt-4.1-mini"]
    AGENT -->|"hybrid search · RRF"| PG[("PostgreSQL 16<br/>pgvector HNSW + GIN")]
    ING -->|"text-embedding-3-small"| AOAI
    ING --> PG
    ING -->|"סריקות ותמונות"| DI["Azure AI<br/>Document Intelligence"]
    AGENT -.->|"מדד חי"| CBS["API הלמ״ס"]
    AGENT -.->|"MCP, רק כשהמתג דולק"| WEB["חיפוש באינטרנט"]

    GH["GitHub Actions"] -->|"בדיקות, ואז דיפלוי · OIDC בלי סיסמה"| APP
```

אפליקציית FastAPI אחת מגישה גם את ה-API וגם את הממשק. בלי LangChain ובלי מיקרו-שירותים: כל שלב בצנרת הוא פונקציה קריאה ב-[app/](app/), כדי שאפשר יהיה להראות ולהסביר כל אחד.

<p align="center"><img src="docs/screenshots/how.png" alt="טאב איך זה עובד: תרשים המערכת כפי שהיא רצה" width="100%"></p>

## איך RAG עובד כאן

### 1. קליטה: ממסמך לקטעים במאגר

```mermaid
flowchart LR
    F["קובץ<br/>PDF · DOCX · JPG"] --> R{"יש שכבת<br/>טקסט?"}
    R -->|כן| T["חילוץ טקסט<br/>pypdf · DOCX XML"]
    R -->|לא| O["OCR<br/>Document Intelligence"]
    T & O --> P["מיסוך PII"]
    P --> X["חילוץ שדות<br/>LLM + json_schema"]
    X --> V["בדיקת עיגון<br/>הציטוט קיים בטקסט?"]
    P --> C["חלוקה לסעיפים<br/>+ כותרת הקשר"]
    C --> E["embeddings"] --> DB[("pgvector")]
    V --> DB
```

- **חלוקה לפי סעיפים, לא לפי מספר תווים.** חוזה בנוי מסעיפים, וכל קטע מקבל כותרת הקשר (`[שם המסמך | סעיף 5. מועד המסירה]`), כך שגם קטע קצר נשלף עם ההקשר שלו.
- **OCR ייעודי ולא מודל עם תמונה:** מדויק יותר במספרים ובתאריכים, מחזיר ציון ביטחון לכל מילה, ולא "משלים" טקסט שלא כתוב בעמוד.
- **שדה בלי ציטוט אמיתי מסומן "לא אומת"** ולא מוצג כעובדה.

### 2. שאלה: מהשאילתה לתשובה עם מקור

```mermaid
sequenceDiagram
    autonumber
    participant U as משתמש
    participant S as שרת
    participant L as gpt-4.1-mini
    participant D as pgvector
    U->>S: "מה תקופת הבדק לרטיבות?"
    S->>S: הגבלת קצב, זיהוי injection, מיסוך PII
    S->>L: שאלה + הגדרות הכלים
    L->>S: search_documents("תקופת בדק רטיבות")
    S->>D: vector (cosine) + full-text בעברית
    D-->>S: שתי רשימות דירוג
    S->>S: מיזוג RRF, הסרת קטעים חשודים
    S->>L: הקטעים שנשלפו
    L->>S: תשובה ב-JSON: טקסט + ציטוטים
    S->>S: כל ציטוט חייב להיות קטע שנשלף
    S-->>U: תשובה, מקורות, ו-trace מלא
```

- **Hybrid search:** חיפוש וקטורי מוצא ניסוח שונה באותה משמעות, חיפוש מילים מוצא מספרים, שמות ומונחים מדויקים. RRF ממזג את שני הדירוגים בלי לכייל ציונים.
- **עברית:** "בדירה", "לדירה" ו"שהדירה" הן אותה מילה. השאילתה מקבלת וריאנטים בלי תחיליות, וניקוד מוסר לפני ה-embedding.
- **הסוכן בוחר כלים:** `search_documents`, `get_document_fields`, `query_deals` (SQL פרמטרי בטרנזקציית `READ ONLY`), `index_amount` (מדד חי מהלמ"ס) ו-`web_search` (MCP). המודל ממלא רק ערכים, לעולם לא SQL.
- **בלי מקור, בלי טענה:** התשובה היא JSON לפי סכמה strict, והשרת מסיר כל ציטוט לקטע שלא נשלף בפועל. אם אין מידע: "לא מצאתי מידע על כך במסמכים".

## טכנולוגיות

| שכבה | טכנולוגיה | למה |
|---|---|---|
| מודל שפה | Azure OpenAI `gpt-4.1-mini` | tool calling ו-structured output, זול ומהיר, בתוך מנוי ה-Azure של הפרויקט |
| Embeddings | `text-embedding-3-small` (1,536 ממדים) | איכות טובה לעברית במחיר נמוך |
| מאגר וקטורי | PostgreSQL 16 + pgvector, אינדקס HNSW, ו-GIN ל-full-text | וקטורים, טקסט, עסקאות, לוגים והיסטוריה ב-DB אחד, עם SQL וטרנזקציות |
| OCR | Azure AI Document Intelligence (`prebuilt-read`) | סריקות ותמונות, עם ציון ביטחון |
| Backend | Python 3.12, FastAPI, psycopg 3 | async, Pydantic לולידציה, קוד קצר וקריא |
| Frontend | HTML, CSS ו-JavaScript בלי framework, RTL | בלי build, נטען מיד, מצב בהיר וכהה, מותאם לטלפון |
| ענן | Azure App Service (Linux), Azure Database for PostgreSQL | שירותים מנוהלים, בלי שרתים לתחזק |
| התחברות | App Service Authentication (Easy Auth) + Microsoft Entra ID | מסך התחברות של Microsoft לפני האתר, בלי קוד התחברות |
| CI/CD | GitHub Actions + OIDC | כל push ל-`main`: בדיקות מול Postgres אמיתי, ורק אם עברו, דיפלוי ובדיקת חיים |
| הגבלת קצב | Sliding window בזיכרון או ב-Redis (סקריפט Lua אטומי) | מגן על העלות מפני הצפה ("denial of wallet") |
| מייל | Azure Communication Services | שליחת סיכום שיחה |

## אבטחה ואמינות

- **Prompt injection:** זיהוי בקלט (נחסם לפני המודל, עם 0 טוקנים) ובמסמכים (קטע חשוד מוסר לפני שהוא מגיע למודל). יש מסמך "מורעל" בכוונה, ומתג שמכבה את ההגנות כדי לראות את ההבדל.
- **פרטיות:** ת"ז, טלפונים ומיילים ממוסכים לפני כל שליחה למודל ובתשובה. בלוגים אין שאלות, תשובות או טקסט ממסמכים.
- **עיגון:** ציטוטים בתשובות, ציטוטים בשדות שחולצו, וגם בקלט לכלים: סכום ותאריך שהמודל שולח לחישוב הצמדה חייבים להופיע בטקסט שנשלף.
- **הגבלת קצב:** 10 שאלות בדקה ו-150 ביום למשתמש, 10 העלאות בשעה, תקרה יומית לכל האתר. `429` עם `Retry-After` וכותרות `RateLimit-*`.
- **הרשאות מינימליות:** SQL פרמטרי בלבד ב-`READ ONLY`, זהות ה-CI יכולה לפרוס רק לאתר הזה, ומפתחות רק בהגדרות השרת.

<p align="center"><img src="docs/screenshots/security.png" alt="ניסיון prompt injection נחסם לפני המודל, עם 0 טוקנים ו-0 עלות" width="100%"></p>

## צילומי מסך

| | |
|:---:|:---:|
| <img src="docs/screenshots/docs.png" alt="תיקיית מסמכים: PDF, Word וסריקות"> | <img src="docs/screenshots/fields.png" alt="השדות שה-AI חילץ מחוזה, כל אחד עם ציטוט ואימות"> |
| **מסמכים ותיקיות:** PDF, Word וסריקות, עם הקובץ המקורי והטקסט שה-AI קרא | **שדות שחולצו:** ערך, ציטוט מהמסמך ואימות שהציטוט קיים |
| <img src="docs/screenshots/search.png" alt="השוואה בין חמש שיטות חיפוש על אותה שאילתה"> | <img src="docs/screenshots/evals.png" alt="טאב Evals: precision, recall ו-MRR לכל שיטה"> |
| **השוואת חיפוש:** אותה שאילתה בחמש שיטות, זו לצד זו | **Evals:** סט שאלות זהב ומדדי שליפה לכל שיטה |
| <img src="docs/screenshots/logs.png" alt="טאב לוגים: כל מה שקרה בבקשה אחת"> | <img src="docs/screenshots/how.png" alt="תרשים המערכת"> |
| **לוגים:** רמות, קטגוריות, ו"כל הסיפור" של בקשה אחת | **איך זה עובד:** הארכיטקטורה כפי שהיא רצה עכשיו |

<sub>הצילומים מהרצה מקומית במצב Mock (בלי מפתחות). באתר החי התשובות מגיעות מ-Azure OpenAI. נוצרים מחדש עם `python scripts/make_screenshots.py`.</sub>

## Evals: מדידה ולא תחושה

17 שאלות זהב (14 נמדדות, 3 בלי תשובה במסמכים, שהמערכת צריכה לסרב להן). לכל שאלה יש קטע נכון אחד, ולכן precision@5 המקסימלי הוא 0.2.
הרצה אמיתית של `python -m app.evals --k 5` במצב mock (14.12.2026):

| שיטה | recall@5 | MRR | MRR בשאלות עם תחילית |
|---|---|---|---|
| vector | 1.000 | 0.964 | 1.000 |
| keyword_raw (בלי טיפול בעברית) | 1.000 | 0.889 | 0.742 |
| keyword (עם הסרת תחיליות) | 1.000 | 0.964 | 0.917 |
| **hybrid (RRF)** | 1.000 | 0.964 | 0.917 |
| hybrid_raw | 1.000 | 0.929 | 0.833 |

**מה לומדים:** הסרת תחיליות מעלה את ה-MRR בשאלות עם תחילית מ-0.742 ל-0.917. המאגר קטן (46 קטעים) ולכן כל השיטות קרובות לתקרה: זה כלי להשוואה בין גרסאות, לא benchmark. הניתוח המלא ב-[הסבר המעמיק](docs/deep-dive.md).

## הרצה מקומית

צריך Docker Desktop ו-Python 3.12. בלי מפתחות, המערכת רצה עם ספק **Mock**: embeddings מבוססי n-grams וסוכן מבוסס כללים שמדבר באותו פרוטוקול כמו המודל, כך שכל הצנרת (pgvector, HNSW, RRF, כלים, בדיקת ציטוטים) עובדת באמת.

```powershell
docker compose up -d
python -m venv .venv; .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

פותחים http://localhost:8000. למעבר ל-Azure OpenAI: מעתיקים את `.env.example` ל-`.env` וממלאים endpoint ומפתח. המערכת מזהה את השינוי ובונה מחדש את ה-embeddings.

```powershell
python -m pytest -q          # 189 בדיקות; בדיקות ה-DB נדלגות אם Docker לא רץ
python -m app.evals --k 5    # Evals מהשורה
```

## דיפלוי

- **הקמה ראשונה:** [deploy/azure-deploy.ps1](deploy/azure-deploy.ps1) יוצר את כל המשאבים (Azure OpenAI, PostgreSQL, App Service), בלי להדפיס סיסמאות או מפתחות. אפשר להריץ שוב בבטחה: משאב שקיים ממשיך מאיפה שעצר.
- **מכאן והלאה:** כל push ל-`main` עובר [GitHub Actions](.github/workflows/deploy.yml): בדיקות מול Postgres עם pgvector, בניית הספריות מראש, דיפלוי, והמתנה ש-`/api/health` יחזיר `ok`.
- **עלות:** App Service F1 (חינם), PostgreSQL B1ms בערך $15-20 לחודש, והמודל סנטים בודדים לעשרות שאלות.

הפרטים, כולל מה שקרה בפועל במנוי Free Trial ואיך נפתר, ב-[הסבר המעמיק](docs/deep-dive.md#דיפלוי-ל-azure).

## מבנה הפרויקט

```
app/
  main.py         FastAPI: נתיבים, אימות קלט, middleware
  agent.py        לולאת הסוכן, הכלים, בדיקת הציטוטים
  retrieval.py    vector / keyword / hybrid RRF מעל pgvector
  hebrew.py       נרמול, ניקוד, וריאנטים בלי תחיליות
  chunking.py     חלוקה לפי סעיפים עם כותרת הקשר
  ingest.py       קליטת מסמכים: קריאה, PII, שדות, קטעים, embeddings
  parsing.py      PDF, DOCX, TXT;  ocr.py: Document Intelligence
  extraction.py   חילוץ שדות עם json_schema ובדיקת עיגון
  security.py     זיהוי injection ומיסוך PII
  ratelimit.py    sliding window בזיכרון או ב-Redis (lua/)
  evals.py        precision@k, recall@k, MRR
  cpi.py          מדד חי מהלמ"ס;  mcp_web.py: לקוח MCP לחיפוש באינטרנט
  logbook.py      לוגים מובנים;  history.py: היסטוריית שיחות;  mailer.py
static/           הממשק: index.html, app.js, style.css
data/             מסמכי הדוגמה, עסקאות, סט שאלות הזהב
tests/            189 בדיקות: יחידה, DB אמיתי, Redis אמיתי, שירותים מדומים
deploy/           סקריפטי הקמה ל-Azure
scripts/          יצירת נתונים, קבצי דוגמה, צילומי מסך, בדיקות API
```

## מה הייתי מוסיף בפרודקשן

- **הרשאות לפי משתמש:** Row-Level Security ב-Postgres, כך שכל משתמש רואה רק את המסמכים של הפרויקטים שלו.
- **חיפוש:** reranking עם cross-encoder אחרי השליפה, ו-BM25 או Azure AI Search עם analyzer עברי במקום `ts_rank`.
- **סודות ורשת:** Key Vault ו-Managed Identity במקום מפתחות בהגדרות, ו-DB ברשת פרטית.
- **Evals לתשובות:** LLM-as-judge לנאמנות למקור ולשלמות, שרץ ב-CI על כל שינוי בפרומפט.
- **תפעול:** Application Insights, streaming של תשובות, וקליטת מסמכים בתור ברקע.
