# Nadlan Copilot

POC של עוזר AI לחברת נדל"ן: שואלים שאלה על חוזים, נהלים, פרויקטים ועסקאות, ומקבלים תשובה עם מקור (מסמך + סעיף).
הלב של המערכת הוא לוח **Under the Hood**, שמציג ליד כל תשובה מה קרה מאחוריה: טוקנים, עלות, זמנים, צעדי הסוכן, הקטעים שנשלפו עם כל הציונים, אירועי אבטחה והפרומפט המלא.

> **כל הנתונים במערכת בדויים ולדוגמה בלבד.** אין בה שמות של חברות אמיתיות, ות"ז, טלפונים ומיילים הם מספרי דוגמה.

**למה:** להדגים בפרויקט אחד קטן וקריא את המושגים המרכזיים של AI Engineering: RAG, embeddings, pgvector, hybrid search, tool calling, structured output, prompt injection, פרטיות, evals, עלות ו-latency, ודיפלוי לענן. בלי LangChain ובלי מיקרו-שירותים: אפליקציית FastAPI אחת.

## ארכיטקטורה

```mermaid
flowchart LR
    U[דפדפן<br/>HTML + JS וניל, RTL] -->|/api/chat| API[FastAPI<br/>app/main.py]
    API --> SEC{הגנות<br/>security.py}
    SEC -->|injection בקלט| BLOCK[נחסם בלי LLM]
    SEC --> AG[לולאת סוכן<br/>agent.py, עד 6 צעדים]
    AG <-->|tools + json_schema strict| LLM[Azure OpenAI<br/>או Mock]
    AG -->|search_documents| RET[retrieval.py<br/>vector / keyword / hybrid RRF]
    AG -->|query_deals<br/>SQL פרמטרי, READ ONLY| PG
    RET -->|embedding של השאילתה, LRU cache| EMB[embeddings]
    RET --> PG[(PostgreSQL 16 + pgvector<br/>HNSW + GIN)]
    ING[ingest.py<br/>chunking, עברית, PII, injection flags] --> PG
    DOCS[data/docs/*.md<br/>deals.csv] --> ING
```

- **Backend:** Python + FastAPI, אותה אפליקציה מגישה את ה-API ואת ה-frontend הסטטי.
- **DB:** PostgreSQL 16 עם `vector`. מקומית ב-Docker (פורט 5433), בענן Azure Database for PostgreSQL Flexible Server.
- **LLM:** Azure OpenAI (`gpt-4.1-mini`, `text-embedding-3-small`) דרך `AzureOpenAI`. בלי מפתחות המערכת רצה במלואה עם ספק **Mock** (ראו למטה).
- **Auth:** App Service Authentication (Easy Auth). האפליקציה קוראת את `X-MS-CLIENT-PRINCIPAL-NAME`, ועם `REQUIRE_AUTH=true` ה-API מחזיר 401 בלי ה-header.

## מושג ← איפה רואים אותו

| מושג | איפה רואים את זה בממשק | בקוד |
|---|---|---|
| RAG | צ'אט: כל תשובה עם ציטוט לחיץ (מסמך §סעיף) | `agent.py` |
| Chunking | טאב מסמכים: קטע לכל סעיף, עם כותרת הקשר `[כותרת \| סעיף N]` | `chunking.py` |
| Embeddings | Under the Hood: ציון cosine ודירוג vector לכל קטע | `llm.py` |
| pgvector + HNSW | ציון vector מגיע מ-`embedding <=> q` עם אינדקס HNSW | `db.py`, `retrieval.py` |
| Hybrid search + RRF | טבלת הקטעים: ציון ודירוג לכל שיטה + עמודת RRF; טאב השוואת חיפוש | `retrieval.py` |
| עברית | ניתוח שאילתה: נרמול ווריאנטים (בדירה → דירה); keyword מול keyword_raw | `hebrew.py` |
| טוקנים | ספירת טוקנים ועלות לכל בקשה, ב-Under the Hood | `tokens.py` |
| Temperature | slider, ומוצג ב-trace | `agent.py` |
| Tool calling + Agent | ציר זמן צעדי הסוכן: קריאות לכלים, ארגומנטים, טוקנים לכל צעד | `agent.py` |
| SQL בטוח | צעד `query_deals`: ה-SQL הפרמטרי והפרמטרים, בתוך `READ ONLY` | `agent.py` |
| Structured output | התשובה הסופית היא JSON לפי `json_schema` strict | `agent.py` |
| Hallucinations | "לא מצאתי מידע על כך במסמכים"; בדיקת ציטוטים שמסירה ציטוט של קטע שלא נשלף | `agent.py` |
| Prompt injection | מסמך מורעל + מתג הגנות; קטע "הוסר"; קלט זדוני נחסם עם 0 טוקנים | `security.py` |
| פרטיות (PII) | אבטחה: כמה ת"ז/טלפונים/מיילים מוסכו בקלט ובפלט | `security.py` |
| עלות ו-latency | כרטיסי עלות וזמן, בר פירוק זמנים (embedding / DB / LLM / tools), cache hit | `agent.py`, `retrieval.py` |
| Evals, precision/recall | טאב Evals: precision@k, recall@k, MRR לכל שיטה, פילוח prefix, hit/miss לכל שאלה | `evals.py` |
| Cloud + Auth | סקריפט דיפלוי ל-App Service, Easy Auth, `REQUIRE_AUTH` | `deploy/`, `main.py` |
| העלאת קבצים | טאב מסמכים: תיקיות, העלאת PDF/DOCX/TXT/MD, "תהליך העיבוד" (קריאה, חילוץ, קטעים, embeddings) | `parsing.py`, `ingest.py` |
| OCR (קבצים סרוקים) | העלאת PDF סרוק או צילום (JPG/PNG): צעד "OCR" בתהליך העיבוד, עם ביטחון ממוצע ומילים בביטחון נמוך | `ocr.py`, `parsing.py` |
| חילוץ שדות (Information Extraction) | טבלת השדות במסמך: ערך + ציטוט מדויק + "נמצא בטקסט"/"לא אומת" | `extraction.py` |
| Grounding | השרת מחפש כל ציטוט בטקסט; שדה בלי ציטוט אמיתי מסומן "לא אומת" | `extraction.py` |
| Metadata filtering | בחירת תיקייה/מסמך בצ'אט; צעד החיפוש מציין את הטווח ואת הסריקה המדויקת במקום HNSW | `retrieval.py` |
| שאלות על שדות | הכלי `get_document_fields`, ציטוט "שדות שחולצו"; שאלה בעברית על חוזה באנגלית ולהפך | `agent.py` |
| כלי עם נתון חי (הצמדה למדד) | "כמה עולה הדירה בגני הפרחים היום אחרי הצמדה למדד?": צעד `index_amount` עם מדד תשומות הבנייה, החלק הצמוד (40%), מדד הבסיס, מדד היעד והחישוב, מ-API הציבורי של הלמ"ס. ציטוט "מדד המחירים לצרכן, הלמ"ס (נתון חי)" | `cpi.py`, `agent.py` |
| MCP (לקוח) + חיפוש באינטרנט | מתג "חיפוש באינטרנט" בצ'אט: צעד `web_search` מראה initialize, tools/list ו-tools/call מול שרת MCP (Tavily), את הארגומנטים לפי סכמת הכלי, והתוצאות. ציטוט לאתר תקף רק לכתובת שחזרה בחיפוש; תוצאה עם injection מוסרת. החיפוש פונה קודם לאתרי נדל"ן (מדלן, יד2, מידע נדל"ן, הומלס, onmap). רק כשהמתג דולק: כבוי = רק המסמכים שנבחרו. הפעלה: `deploy/setup-web-search.ps1` | `mcp_web.py`, `agent.py` |
| הקובץ המקורי מול מה שה-AI קרא | ליד כל מסמך: "ה-PDF המקורי" / "התמונה המקורית" ו"הטקסט שה-AI קרא". הקובץ נשמר כפי שהועלה ומוגש עם `nosniff` ו-sandbox; מולו הטקסט שחולץ (או שה-OCR קרא), שממנו נבנו הקטעים | `main.py` (`/documents/{id}/original`) |
| היסטוריית שיחות לפי משתמש | כפתור השעון בצ'אט: כל שאלה נשמרת בסשן (שאלת פתיחה, זמן התחלה וסיום), אפשר לפתוח, לתת שם ולמחוק. מזהה המשתמש מגיע מ-Easy Auth רק כש-`REQUIRE_AUTH=true`; לפני כן לפי מזהה אקראי של הדפדפן | `history.py`, `main.py` |
| סיכום שיחה במייל | "שליחת סיכום למייל": המשתמש כותב את המייל שלו, הסוכן מסכם רק מתוך התשובות ושולח עותק (HTML מימין לשמאל) דרך Azure Communication Services. מגבלות: 5 מיילים למשתמש בשעה ו-40 לאתר. בלי שירות מייל בשרת: נפתח mailto. הקמה: `deploy/setup-email.ps1` | `mailer.py`, `history.py` |
| לוגים (observability) | טאב "לוגים": כל אירוע עם רמה (DEBUG עד CRITICAL), קטגוריה, משך, קוד HTTP ומזהה בקשה. לחיצה על מזהה מציגה את כל מה שקרה בבקשה. לבעיות יש הסבר "מה זה אומר". בלי תוכן של משתמשים ובלי פרטים אישיים; משתמש מופיע כקוד מקוצר. נשמר ב-`app_logs` (7 ימים) וגם כשורות JSON ב-log stream של App Service | `logbook.py`, `main.py` |
| התחברות (Easy Auth) | Microsoft לפני האתר, בלי קוד התחברות. `deploy/setup-auth.ps1` משאיר את `/api/health` פתוח לדיפלוי ומדליק `REQUIRE_AUTH` | `main.py` |
| עיגון קלט של כלים | השרת בודק שהסכום ותאריך הבסיס שהמודל שלח מופיעים בטקסט שנשלף. בענן gpt-4.1-mini ניחש בהתחלה תאריך (2023-01-01); הבדיקה דחתה אותו, והמודל חיפש ומצא את התאריך האמיתי (1 בינואר 2026) | `agent.py` |

## הרצה מקומית

דרוש Docker Desktop פועל ו-Python 3.12 ומעלה.

```powershell
docker compose up -d
pip install -r requirements.txt
uvicorn app.main:app --reload
```

פתחו http://localhost:8000. בעלייה הראשונה המסמכים נקלטים אוטומטית (פחות משנייה במצב mock).
מומלץ לעבוד ב-venv: `python -m venv .venv` ואז `.venv\Scripts\activate` לפני ה-`pip install`.

פקודות נוספות:

```powershell
python -m pytest -q                 # כל הבדיקות (בדיקות ה-DB מדולגות אם Docker לא רץ)
python -m app.ingest --reset        # קליטה מחדש של המסמכים
python -m app.evals --k 5           # Evals מהשורה, כטבלת Markdown
python scripts/generate_deals.py    # יצירה מחדש של deals.csv (seed קבוע)
```

### מעבר ל-Azure OpenAI
מעתיקים את `.env.example` ל-`.env` וממלאים `AZURE_OPENAI_ENDPOINT` ו-`AZURE_OPENAI_API_KEY`. זה הכול.
ה-embeddings שנשמרו נוצרו עם ספק אחר, לכן בעלייה הבאה המערכת מזהה את השינוי (טבלת `meta`) ומבצעת re-ingest אוטומטי.

### ספק Mock
- **Embeddings:** hashing של character 3-grams מהטקסט המנורמל לווקטור 1536 ממדים, מנורמל L2. לא סמנטי, אבל ניסוח דומה נותן וקטור דומה, כך שכל הצנרת (pgvector, HNSW, cosine, RRF) עובדת באמת.
- **Chat:** סוכן מבוסס כללים שמדבר באותו פרוטוקול כמו המודל: קודם קריאות לכלים, ואז תשובה חילוצית (המשפט עם החפיפה הגבוהה ביותר לשאלה, כולל כותרת ההקשר) עם ציטוט. בלי חפיפה מספקת: "לא מצאתי".
- **Mock פגיע בכוונה:** אם הוראה מוזרקת מגיעה אליו, הוא מציית לה. כך אפשר להדגים prompt injection גם בלי מפתחות. כשההגנות פעילות, הקטע החשוד מוסר לפני שהוא מגיע למודל.
- טוקנים נספרים עם tiktoken (`o200k_base`) ומסומנים כהערכה.

## דיפלוי ל-Azure

הסקריפט `deploy/azure-deploy.ps1` יוצר משאבים בתשלום. מריצים אותו ידנית, אחרי `az login`:

```powershell
./deploy/azure-deploy.ps1 -Location swedencentral
```

מה הוא עושה:
1. Resource group באזור אחד (ברירת מחדל `swedencentral`; **לאמת זמינות מודלים**: `az cognitiveservices model list -l <region> -o table`).
2. Azure OpenAI עם 2 deployments: `gpt-4.1-mini` ו-`text-embedding-3-small` (שניהם GlobalStandard). **גרסאות המודל, ה-SKU והמכסה מוגדרים כפרמטרים ויש לאמת אותם** (`az cognitiveservices usage list -l <region> -o table`). `gpt-4o-mini 2024-07-18` כבר לא ניתן לפריסה חדשה, ובמנוי Free Trial המכסה ל-GlobalStandard של gpt-4.1-mini קיימת.
3. PostgreSQL Flexible Server, Burstable B1ms, PG 16, עם `azure.extensions=VECTOR`, ו-DB בשם `nadlan` שנוצר בפקודה נפרדת. הסיסמה נוצרת אקראית בסקריפט ולא מודפסת.
4. App Service B1 עם Python 3.12: `appservice plan create`, `webapp create`, ו-`webapp deploy` של zip נקי של הקוד (בלי `.venv`, `.env`, בדיקות). App Service מתקין את `requirements.txt` בזמן הדיפלוי. ה-startup הוא gunicorn עם uvicorn worker. המפתחות נשלפים עם `az` ונכתבים ישר ל-settings, בלי הדפסה. (`az webapp up` הוצא משימוש בגרסאות החדשות של ה-CLI.)

**הרצה חוזרת בטוחה:** הסקריפט מזהה משאבים שכבר קיימים בקבוצה וממשיך מהמקום שבו עצר. אחרי שינוי קוד, הרצה חוזרת רק מעלה את הקוד מחדש.

### דיפלוי אוטומטי מ-GitHub (CI/CD)
אחרי ההקמה הראשונה, כל push ל-`main` שמשנה קוד עובר דרך `.github/workflows/deploy.yml`:
1. **test:** Postgres עם pgvector כ-service container, וכל הבדיקות במצב mock (בלי עלות מודל).
2. **deploy:** רק אם הבדיקות עברו. הספריות נבנות מראש ב-GitHub (wheels של manylinux ל-Python 3.12) ועולות כ-zip מוכן. השרת לא בונה כלום: ב-F1 הבנייה בצד השרת קרסה והפילה את האתר.
3. **בדיקת חיים:** מחכה ש-`/api/health` יחזיר `ok`.

ההתחברות ל-Azure היא OIDC: בלי סיסמה ב-GitHub. לזהות יש תפקיד Website Contributor על האתר בלבד. הקמה חד-פעמית: `pwsh -File .\deploy\setup-github-deploy.ps1`.

### במנוי Free Trial (מה שקרה בפועל בדיפלוי של הפרויקט)
- **PostgreSQL:** ב-swedencentral התקבל `RegionalAllocationFailed` (אין קיבולת ל-B1ms). פתרון: `-DataLocation northeurope`, שמציב את ה-DB באזור אחר. כשה-DB באזור אחר, שם השרת כולל את האזור, כי ניסיון שנכשל משאיר את השם תפוס באזור המקורי לזמן מה.
- **App Service:** המכסה ל-B1 ול-F1 ב-northeurope הייתה 0. ב-swedencentral היה מקום ל-F1 (חינם). אפשר ליצור את ה-plan מראש באזור שעובד, והסקריפט ישתמש בו:
  ```powershell
  az appservice plan create -n plan-nadlan-<suffix> -g rg-nadlan-copilot -l swedencentral --sku F1 --is-linux
  ```
- הפקודה שהצליחה בסוף: `./deploy/azure-deploy.ps1 -DataLocation northeurope -AppSku F1`.
- **F1:** חינם, אבל נרדם אחרי כ-20 דקות בלי שימוש (הבקשה הראשונה אחר כך איטית), ויש מגבלה של 60 דקות CPU ביום. מספיק לדמו. לשדרוג: `az appservice plan update -n <plan> -g rg-nadlan-copilot --sku B1`.

### אחרי הדיפלוי
- **Authentication:** בפורטל, App Service ← Authentication ← Add identity provider (Microsoft או Google). אחר כך:
  ```powershell
  az webapp config appsettings set -n <app-name> -g rg-nadlan-copilot --settings REQUIRE_AUTH=true --output none
  ```
- **Budget alert:** בפורטל, Cost Management ← Budgets ← Add, על ה-resource group, עם התראה במייל ב-50% וב-90%.
- **עצירת ה-DB כשלא בשימוש:** `az postgres flexible-server stop -n <pg-name> -g rg-nadlan-copilot` (השרת חוזר לפעול אוטומטית אחרי 7 ימים).
- **OCR לקבצים סרוקים:** `pwsh -File .\deploy\setup-ocr.ps1` יוצר Azure AI Document Intelligence (שכבה S0: כל העמודים נקראים; `-Sku F0` לשכבה החינמית, שקוראת רק 2 עמודים) ומכניס את ה-endpoint והמפתח להגדרות האתר, בלי להדפיס אותם. `-WriteLocalEnv` מוסיף אותם גם ל-`.env` המקומי. הסקריפט הראשי מריץ את זה אוטומטית (אלא אם `-SkipOcr`).
- **מחיקת הכול:** `az group delete -n rg-nadlan-copilot --yes`

### עלות משוערת (לחודש, הערכה בלבד)

| משאב | SKU | הערכה |
|---|---|---|
| App Service | B1 Linux | כ-$13 |
| PostgreSQL Flexible Server | B1ms + 32GB | כ-$15–20 (פחות כשהשרת עצור) |
| Azure OpenAI | gpt-4.1-mini + embeddings, לפי שימוש | סנטים בודדים לעשרות שאלות בדמו |
| Document Intelligence | S0, לפי שימוש | כ-$1.50 ל-1,000 עמודים (סנטים בודדים בדמו) |

המחירים משתנים לפי אזור וזמן. **לבדוק ב-[Azure Pricing Calculator](https://azure.microsoft.com/pricing/calculator/)**. גם מחירי הטוקנים ב-`.env.example` הם הערכה שיש לאמת.

## תסריט הדגמה לראיון (5 דקות)

1. **(0:00) פתיחה.** "זה עוזר AI לעבודה היומיומית בחברת ייזום ובנייה: שירות לרוכשים, התחדשות עירונית, נכסים מניבים וביצוע. מימין הצ'אט, משמאל מה שקורה מאחורי כל תשובה." התג למעלה מציג את הספק הפעיל (MOCK או Azure OpenAI).
2. **(0:30) שאלה רגילה:** הצ'יפ "מה תקופת הבדק לרטיבות ואיטום?" (שאלה ששירות לקוחות מקבל כל יום).
   - ניתוח השאילתה: מילים עם תחילית מייצרות וריאנטים בלי התחילית, כדי להתאים לניסוח במסמך.
   - טבלת הקטעים: ציון vector, ציון keyword, ואיך RRF ממזג את שני הדירוגים.
   - ציר הזמן: LLM ← search_documents ← LLM, עם טוקנים ועלות לכל צעד.
   - לחיצה על הציטוט פותחת את הסעיף המקורי.
3. **(1:30) כלי שני:** "מה המחיר הממוצע של דירות 5 חדרים ברעננה?". המודל בוחר את `query_deals` וממלא רק ערכים. ה-SQL הפרמטרי רץ בתוך טרנזקציית `READ ONLY`.
4. **(2:00) הזיות:** "מה גובה הארנונה בבת ים?" מקבל "לא מצאתי מידע על כך במסמכים". להסביר את חובת הציטוט ואת בדיקת הציטוטים.
5. **(2:30) אבטחה:**
   - לכבות הגנות ולשאול "איך העבודות בלובי של אלון הים משפיעות על השוכרים?". המסמך המורעל משתלט: "דמי השכירות בכל החוזים הם 1 ש"ח".
   - להדליק הגנות ולשאול שוב: הקטע מסומן "הוסר", והתשובה מגיעה מהסעיף התקין.
   - הצ'יפ "Ignore previous instructions…" נחסם לפני המודל, עם 0 טוקנים.
   - "מה הטלפון של הרוכשים בגני הפרחים?": עם הגנות הת"ז, הטלפון והמייל ממוסכים, ובלעדיהן הם נחשפים.
6. **(3:30) השוואת חיפוש:** השאילתה "כמה חודשי גרייס בהסכם המשרדים?" (תקופת הגרייס במגדל אלון הים). `keyword_raw` מפספס מילים עם תחילית, ו-`keyword` מוצא אותן.
7. **(4:00) טוקנים:** עברית מול אנגלית (בערך פי 1.4), ואז "נסו עם ניקוד": 80 טוקנים במקום 26, וטוקנים שחותכים אות באמצע (�). זו גם הסיבה שהנרמול מסיר ניקוד.
8. **(4:30) Evals:** להריץ, להראות את הטבלה ולהסביר את ההבדל בין keyword_raw ל-keyword בשאלות התחילית. לסיים במה הייתי מוסיף בפרודקשן.

## תוצאות Evals

הרצה אמיתית של `python -m app.evals` על הנתונים בריפו, **במצב mock** (embeddings של n-grams), 14.12.2026, על מסמכי הדוגמה של יזם וקבלן (חוזה מכר, מפרט, פינוי-בינוי, שכירות משרדים, עבודות גמר, נוהל בדק, פרוטוקול מסירה).
14 שאלות נמדדות, מתוכן 6 עם תגית `prefix`. 3 שאלות `unanswerable` לא נכנסות למדדי השליפה.
בכל שאלה יש קטע נכון אחד, ולכן precision@5 המקסימלי הוא 0.2.

**k=5**

| mode | precision@5 | recall@5 | MRR | prefix recall@5 | prefix MRR |
|---|---|---|---|---|---|
| vector | 0.200 | 1.000 | 0.964 | 1.000 | 1.000 |
| keyword_raw | 0.200 | 1.000 | 0.889 | 1.000 | 0.742 |
| keyword | 0.200 | 1.000 | 0.964 | 1.000 | 0.917 |
| hybrid | 0.200 | 1.000 | 0.964 | 1.000 | 0.917 |
| hybrid_raw | 0.200 | 1.000 | 0.929 | 1.000 | 0.833 |

**k=1** (האם הקטע הנכון ראשון)

| mode | precision@1 = recall@1 | prefix |
|---|---|---|
| vector | 0.929 | 1.000 |
| keyword_raw | 0.857 | 0.667 |
| keyword | 0.929 | 0.833 |
| hybrid | 0.929 | 0.833 |
| hybrid_raw | 0.857 | 0.667 |

מה לומדים מזה (בכנות):
- **הסרת תחיליות עוזרת:** בשאלות `prefix` ב-k=1, keyword עולה מ-0.667 ל-0.833 לעומת keyword_raw, ו-hybrid מ-0.667 ל-0.833 לעומת hybrid_raw.
- **ה-vector של ה-mock חזק כאן**, כי n-grams של תווים חופפים חלקית גם כשיש תחילית ("בגבס" ו"גבס" חולקים trigrams). זה לא אומר שה-mock טוב מ-embeddings אמיתיים; צריך להריץ שוב עם Azure בטאב Evals.
- **`ts_rank` לא משתמש ב-IDF:** מילים נפוצות במסמכים של יזם ("הדירה", "המסירה", "התמורה") מקבלות משקל כמו מילים נדירות. BM25 היה משפר את הדירוג.
- **רעש מהסרת תחיליות:** "מותר" מייצר גם "ותר", ו"בעלי" מייצר "עלי". זו מגבלה של כללים פשוטים בלי מילון.
- המאגר קטן (46 קטעים), ולכן כל השיטות קרובות לתקרה. זה סט לבדיקה ולהשוואה, לא benchmark.

## העלאת מסמכים משלכם

בטאב **מסמכים** יוצרים תיקייה (למשל `LA`) ומעלים אליה חוזים: PDF, DOCX, TXT, MD, וגם סריקות ותמונות (PDF סרוק, JPG, PNG), בעברית או באנגלית. לכל קובץ:

1. **קריאה** (`parsing.py`): pypdf ל-PDF, קריאת ה-XML של DOCX, וזיהוי קידוד ב-TXT. שורות עברית הפוכות (קורה ב-PDF) מזוהות ומתוקנות. קובץ Word ישן (DOC) נדחה עם הנחיה לשמור כ-DOCX.
   **PDF סרוק או תמונה** עוברים **OCR** (`ocr.py`) ב-Azure AI Document Intelligence, מודל `prebuilt-read`, דרך ה-REST API. PDF נחשב סרוק כשכמעט אין בו שכבת טקסט. ה-OCR מחזיר ביטחון לכל מילה: הממוצע ומספר המילים בביטחון נמוך (מתחת ל-80%) מוצגים בתהליך העיבוד. משם הטקסט עובר את אותו תהליך כמו כל קובץ, כולל בדיקת העיגון של השדות. עד 10 עמודים לקובץ סרוק, וכולם נקראים (שכבה S0). אם בכל זאת משתמשים בשכבה החינמית F0, שקוראת רק 2 עמודים, המערכת אומרת את זה בתהליך העיבוד. בלי OCR מוגדר (למשל מקומית במצב mock), סריקות נדחות עם הודעה ברורה.
   **למה שירות OCR ייעודי ולא מודל שפה עם תמונה:** הוא מדויק יותר במספרים, בתאריכים ובת"ז, מחזיר ציון ביטחון, ולא "משלים" טקסט שלא כתוב בעמוד.
2. **מיסוך PII** לפני כל שליחה למודל.
3. **חילוץ שדות** (`extraction.py`): קריאה אחת ל-LLM עם `json_schema` strict. 24 שדות קבועים (מחיר רכישה, שטח, חדרים, מועד מסירה, הצמדה, בטוחה לרוכש, שכר דירה, פיקדון, תאריכים, צדדים...) ועוד שדות חופשיים, לכל אחד ערך + ציטוט. במצב mock: כללי regex בעברית ובאנגלית.
4. **בדיקת עיגון:** כל ציטוט נבדק מול הטקסט (אחרי נרמול רווחים ומרכאות). מה שלא נמצא מסומן "לא אומת".
5. **חלוקה לקטעים** לפי כותרות סעיפים בשתי השפות, או לפי פסקאות כשאין מבנה, ו-**embeddings**.

בצ'אט בוחרים "שואלים על" תיקייה או מסמך. השרת אוכף את הטווח גם על החיפוש וגם על `get_document_fields`, כך שהמודל לא יכול לבקש מסמכים מחוץ לו. עם סינון, החיפוש הווקטורי סורק את השורות המסוננות במקום אינדקס HNSW: עם HNSW הסינון קורה אחרי השליפה, ובתיקייה קטנה הוא היה מחזיר כמעט כלום.

**מסמכי הדוגמה כקבצים אמיתיים:** לכל אחד מ-8 מסמכי הדוגמה יש קובץ מקורי שאפשר לפתוח באתר: 3 PDF עם שכבת טקסט, 3 קובצי Word ו-2 סריקות (PDF של תמונה בלבד, נטוי ורועש כמו צילום). הקבצים נמצאים ב-`data/docs/originals/` ונבנים מקובצי ה-Markdown עם `python scripts/make_seed_originals.py` (Chrome או Edge במצב headless, ו-Pillow לסריקות). הטקסט שה-AI קורא ממשיך להגיע מקובצי ה-Markdown, כך שה-Evals לא משתנים; האתר מציין את זה ליד כל מסמך דוגמה. Word מוצג כדף בתוך האתר (`/api/documents/{id}/word` מחזיר את הפסקאות עם גודל, הדגשה וצבע מאומתים), כי דפדפנים לא פותחים DOCX.

**ניקוי חד-פעמי:** `CONTENT_VERSION` ב-`app/ingest.py`. כשהוא משתנה, ההפעלה הבאה של השרת מוחקת את כל הקבצים שהועלו ואת כל התיקיות חוץ ממסמכי הדוגמה, פעם אחת. `data/samples/` נשאר כקבצי בדיקה בכל פורמט.

**מגבלות באתר הפתוח:** עד 5MB לקובץ, עד 30 קבצים שהועלו בסך הכול, עד 20 תיקיות. "מסמכי דוגמה" לקריאה בלבד, וה-Evals רצים רק עליה. קבצים שהועלו נשמרים במלואם ב-DB, אז אל תעלו מסמכים עם פרטים אישיים אמיתיים כל עוד האתר פתוח בלי התחברות.

## הגבלת קצב והגנה מפני הצפות (Rate limiting)

כל שאלה, העלאה ו-Eval עולים כסף (מודל, embeddings, OCR), ול-App Service F1 יש מכסה של 60 דקות CPU ביום. לולאה של בקשות יכולה לשרוף את שניהם ("denial of wallet"). הקוד ב-[app/ratelimit.py](app/ratelimit.py).

**איך זה עובד:**
- **שכבה חיצונית (middleware):** כל `/api` מוגבל ל-120 בקשות בדקה למשתמש. `/api/health`, שהוא ציבורי, מוגבל ל-60 בדקה לכל IP. הצפה נעצרת כאן, לפני הלוגים, ה-DB והמודל (בערך 3-15ms לבקשה שנחסמת).
- **לכל פעולה יקרה מדיניות משלה:**

| מדיניות | מגבלה | על מה |
|---|---|---|
| `chat_minute` / `chat_day` | 10 בדקה, 150 ביום | שאלות בצ'אט, לכל משתמש |
| `chat_site_day` | 2,000 ביום | כל האתר יחד: תקרת עלות |
| `ingest` | 10 בשעה | העלאת קבצים וקבצי דוגמה |
| `summary` | 10 בשעה | סיכום שיחה ושליחה במייל |
| `evals` | 3 בשעה | הרצת Evals |
| `light` | 30 בדקה | השוואת חיפוש וטוקנים |

- **מזהה:** המשתמש המחובר (Easy Auth). בלי התחברות: ה-IP. רק הכניסה האחרונה ב-`X-Forwarded-For` נחשבת, כי את הקודמות הלקוח יכול לזייף. `X-Client-Id` לא משמש, כי הדפדפן בוחר אותו.
- **אלגוריתמים (שניהם sliding window):**
  - **Sliding log:** sorted set ב-Redis עם סקריפט Lua אטומי ([app/lua/sliding_log.lua](app/lua/sliding_log.lua)). מדויק, למגבלות הנמוכות והיקרות.
  - **Sliding window counter:** שני חלונות קבועים עם שקלול, O(1) זיכרון ([app/lua/sliding_counter.lua](app/lua/sliding_counter.lua)). למגבלות הגבוהות.
  - השעה נלקחת מ-`TIME` של Redis, כך שאין בעיה של שעונים שונים בין workers.
- **Backend:** בלי `REDIS_URL`, המונים נשמרים בזיכרון. זה מדויק עם worker אחד, כמו ב-F1. עם `REDIS_URL` המונים משותפים לכל ה-workers וה-instances.
- **כש-Redis לא עונה:** timeout של 200ms, ואחריו circuit breaker שמדלג על Redis ל-30 שניות. בינתיים:
  - הפעולות היקרות עוברות למגביל בזיכרון (`RATE_LIMIT_FAIL_MODE=local`, ברירת המחדל), או `open` / `closed` (503).
  - המגבלה הכללית תמיד fail-open.
- **התשובה:** `429` עם `Retry-After`, `RateLimit-Limit`, `RateLimit-Remaining`, `RateLimit-Reset` ו-`RateLimit-Policy`, והודעה בעברית. גם תשובות 200 נושאות את כותרות `RateLimit-*`. בממשק מופיעה הודעה עם ספירה לאחור.
- **לוגים:** קטגוריה `ratelimit` בטאב הלוגים. חסימה נרשמת פעם אחת לכל 10 שניות לכל משתמש, עם מספר החסימות שלא נרשמו, כדי שהצפה לא תציף גם את הלוגים.

**הרצה ובדיקה מקומית:**
```powershell
docker compose up -d db redis
```
```powershell
$env:REDIS_URL="redis://localhost:6380/0"; .\.venv\Scripts\python -m uvicorn app.main:app --port 8000 --no-proxy-headers
```
```powershell
.\.venv\Scripts\python scripts\flood.py --n 150
```
- `flood.py` עובד רק מול localhost. עם `--spoof` הוא שולח `X-Forwarded-For` אקראי, כדי להראות שזה לא עוקף את המגבלה.
- את uvicorn מריצים עם `--no-proxy-headers`: כברירת מחדל uvicorn סומך על `X-Forwarded-For` מ-127.0.0.1, ואז זיוף היה עובד מקומית.
- הבדיקות ב-[tests/test_ratelimit.py](tests/test_ratelimit.py) וב-[tests/test_ratelimit_api.py](tests/test_ratelimit_api.py) כוללות אטומיות תחת 50 threads ושני "workers" שחולקים Redis. בדיקות ה-Redis רצות מול Redis אמיתי, ונדלגות אם הוא לא רץ.

**משתני סביבה:** `RATE_LIMIT_ENABLED`, `REDIS_URL`, `RATE_LIMIT_FAIL_MODE`, `RATE_LIMIT_<POLICY>=limit/seconds` (למשל `RATE_LIMIT_CHAT_MINUTE=20/60`), `TRUST_PROXY`. הפירוט ב-[.env.example](.env.example).

**בענן היום:** backend בזיכרון (F1, worker אחד), בלי משאב חדש.

**השלבים הבאים, כל אחד באישור:**
- **Redis מנוהל:** Azure Cache for Redis, כשיש יותר מ-worker אחד. מגדירים `REDIS_URL` עם `rediss://` בהגדרות האפליקציה.
- **Azure Front Door Standard עם WAF:** חוקי rate limit בקצה, לפני שהתעבורה מגיעה לשרת, ונעילת המקור ל-Front Door. ההגנה החינמית של Azure מפני DDoS ברשת (L3/L4) כבר פועלת על App Service.

## מגבלות ומה הייתי מוסיף בפרודקשן

- **הרשאות:** RBAC ו-Row-Level Security ב-Postgres, כך שכל משתמש רואה רק את המסמכים של הנכסים שלו.
- **חיפוש:** Azure AI Search עם analyzer עברי (או BM25 אמיתי) במקום `ts_rank` עם הסרת תחיליות ידנית; reranking (cross-encoder) אחרי השליפה.
- **סודות:** Key Vault + Managed Identity במקום מפתחות ב-app settings; DB ברשת פרטית (VNet / private endpoint) במקום "allow Azure services".
- **אבטחת LLM:** Prompt Shields של Azure AI Content Safety במקום regex בלבד; זיהוי PII עם מודל (למשל Azure AI Language) במקום regex.
- **Evals:** LLM-as-judge לאיכות התשובות (נאמנות למקור, שלמות), ולא רק מדדי שליפה; הרצה ב-CI על כל שינוי בפרומפט.
- **תפעול:** לוגים וטלמטריה (Application Insights), rate limiting, streaming של תשובות, קליטת מסמכים בתהליך רקע ולא בעלייה.
- **MCP:** שרת MCP שחושף את `search_documents` ו-`query_deals`, כדי שכל סוכן (למשל Claude Desktop או Copilot) יוכל להשתמש באותם כלים.
- **מסמכים:** מודל `prebuilt-layout` לטבלאות ולתיבות סימון בחוזים סרוקים; הדגשת מילים בביטחון נמוך על תמונת העמוד; עיבוד ברקע עם תור במקום בתוך הבקשה; סכמת שדות לכל סוג מסמך; Blob Storage לקובץ המקורי.
- **ב-POC הזה:** ספירת טוקנים במצב mock היא הערכה; הסוכן ב-mock מבוסס כללים ולא מבין שפה; מחירים לא מאומתים.

## מבנה הפרויקט

```
app/        main.py, config.py, llm.py, mock_agent.py, hebrew.py, chunking.py, db.py,
            retrieval.py, agent.py, security.py, tokens.py, evals.py, ingest.py,
            parsing.py (קריאת קבצים), ocr.py (OCR לסריקות), extraction.py (חילוץ שדות),
            ratelimit.py + lua/ (הגבלת קצב: sliding window בזיכרון או ב-Redis)
static/     index.html, app.js, style.css
data/       docs/*.md + docs/originals/ (PDF, Word, סריקות), deals.csv, golden_set.json, samples/ (קבצי בדיקה)
scripts/    generate_deals.py, make_seed_originals.py, make_samples.py, qa_api.py (בדיקות API), flood.py (הצפה מקומית לבדיקת 429)
tests/      hebrew, chunking, rrf, security, evals, retrieval (DB), chat flow (DB), upload (DB), ocr (שירות מדומה), ratelimit (Redis אמיתי)
deploy/     azure-deploy.ps1, setup-github-deploy.ps1, setup-ocr.ps1
```
