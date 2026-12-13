// Nadlan Copilot frontend: vanilla JS, no build step.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
const fmt = {
  int: (n) => (n ?? 0).toLocaleString("en-US"),
  ms: (n) => `${(n ?? 0).toFixed(n < 10 ? 1 : 0)} ms`,
  usd: (n) => `$${(n ?? 0).toFixed(6)}`,
  score: (n) => (n == null ? "–" : Number(n).toFixed(3)),
  pct: (n) => (n == null ? "–" : Number(n).toFixed(3)),
};
const num = (s) => `<span class="num">${s}</span>`;

async function api(path, body) {
  const opts = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  const res = await fetch(`/api${path}`, opts);
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = JSON.stringify((await res.json()).detail); } catch { /* keep statusText */ }
    throw new Error(`${res.status}: ${detail}`);
  }
  return res.json();
}

// ---------------------------------------------------------------- tabs
const loaded = {};
function showTab(name) {
  $$(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
  $$(".tab-panel").forEach((p) => (p.hidden = p.id !== `tab-${name}`));
  if (name === "docs" && !loaded.docs) { loaded.docs = true; loadDocs(); }
}
$$(".tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

// ---------------------------------------------------------------- header
async function loadHeader() {
  try {
    const [cfg, me] = await Promise.all([api("/config"), api("/me")]);
    const badge = $("#provider-badge");
    badge.textContent = cfg.provider === "mock" ? "MOCK" : "Azure OpenAI";
    badge.className = `provider ${cfg.provider}`;
    badge.title = `chat: ${cfg.chat_model} | embeddings: ${cfg.embedding_model}`;
    $("#user-name").textContent = me.user ? `מחובר: ${me.user}` : "";
    fillHow(cfg);
  } catch (e) {
    $("#provider-badge").textContent = "השרת לא זמין";
  }
}

// ---------------------------------------------------------------- how it works
// Azure region codes -> readable names (only the ones we deploy to, plus a fallback).
const REGIONS = {
  swedencentral: "שוודיה", northeurope: "אירלנד", westeurope: "הולנד", francecentral: "צרפת",
  uksouth: "בריטניה", germanywestcentral: "גרמניה", israelcentral: "ישראל",
};
function regionName(code) {
  if (!code) return null;
  const key = code.toLowerCase().replace(/\s+/g, "");
  return REGIONS[key] ? `${REGIONS[key]} (${key})` : code;
}

async function fillHow(cfg) {
  const d = cfg.deployment || {};
  const azure = cfg.provider === "azure";
  const cloud = d.hosting && d.hosting.startsWith("Azure");
  const set = (k, v) => $$(`[data-how="${k}"]`).forEach((el) => (el.textContent = v));

  const appWhere = cloud ? [regionName(d.app_region), d.app_sku && `תוכנית ${d.app_sku}`].filter(Boolean).join(", ") : "המחשב המקומי";
  const dbWhere = d.database && d.database.startsWith("Azure") ? (regionName(d.db_region) || "Azure") : "Docker מקומי";
  const llmWhere = azure ? (regionName(d.openai_region) || "Azure") : "Mock: רץ מקומית, בלי מפתחות";

  set("hosting", cloud ? `Azure App Service${d.app_region ? `, ${regionName(d.app_region)}` : ""}` : "מחשב מקומי (uvicorn)");
  set("chat_model", cfg.chat_model);
  set("embedding_model", cfg.embedding_model);
  set("database", d.database && d.database.startsWith("Azure") ? `Azure PostgreSQL${d.db_region ? `, ${regionName(d.db_region)}` : ""}` : "PostgreSQL ב-Docker");

  set("app_title", cloud ? "Azure App Service" : "שרת מקומי");
  set("app_where", appWhere);
  set("llm_title", azure ? "Azure OpenAI" : "Mock provider");
  set("llm_where", llmWhere);
  set("chat_model_li", `צ'אט: ${cfg.chat_model}`);
  set("embedding_model_li", `Embeddings: ${cfg.embedding_model}`);
  set("db_title", d.database && d.database.startsWith("Azure") ? "Azure PostgreSQL + pgvector" : "PostgreSQL + pgvector");
  set("db_where", dbWhere);

  set("app_cell", cloud ? appWhere : "לא בשימוש כרגע: האתר רץ מקומית");
  set("llm_cell", azure ? `${llmWhere}. ${cfg.chat_model} ו-${cfg.embedding_model}` : "לא בשימוש כרגע: מצב Mock");
  set("db_cell", d.database && d.database.startsWith("Azure") ? `${dbWhere}. Flexible Server, Burstable B1ms, PostgreSQL 16` : "לא בשימוש כרגע: Docker מקומי");
  set("auth_cell", d.auth_required ? "פעיל: נדרשת התחברות" : "כבוי כרגע: האתר פתוח");

  // Explain the split regions only when they actually differ.
  const note = $('[data-how="region_note"]');
  if (cloud && d.db_region && d.app_region && regionName(d.db_region) !== regionName(d.app_region)) {
    note.textContent = `שרת האפליקציה ו-Azure OpenAI נמצאים ב${REGIONS[d.app_region.toLowerCase().replace(/\s+/g, "")] || d.app_region}, וה-DB ב${REGIONS[d.db_region] || d.db_region}, כי בזמן הדיפלוי לא הייתה קיבולת לשרת DB קטן באותו אזור. כל שאילתה ל-DB חוצה אזורים ומוסיפה כמה עשרות מילישניות. בפרודקשן הייתי שם את כולם באותו אזור.`;
    note.hidden = false;
  }

  const p = cfg.prices_per_million_usd;
  set("prices", `המחירים שהמערכת משתמשת בהם לחישוב העלות (למיליון טוקנים, הערכה בלבד): קלט למודל $${p.chat_input}, פלט $${p.chat_output}, embeddings $${p.embedding}. הפלט יקר פי ארבעה מהקלט, ולכן התשובות קצרות וממוקדות.`);

  try {
    const health = await api("/health");
    const docs = await api("/documents");
    set("corpus", `${docs.length} מסמכים, ${health.chunks} קטעים`);
  } catch { set("corpus", "–"); }
}

// ---------------------------------------------------------------- chat
const tempInput = $("#temperature");
tempInput.addEventListener("input", () => ($("#temp-val").textContent = tempInput.value));
$("#defenses").addEventListener("change", (e) => {
  $("#defenses-state").textContent = e.target.checked ? "פעילות" : "כבויות";
});
$$(".samples .chip").forEach((c) =>
  c.addEventListener("click", () => {
    if (busy) return;
    $("#question").value = c.textContent;
    ask();
  })
);
$("#ask").addEventListener("submit", (e) => { e.preventDefault(); ask(); });
$("#question").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(); }
});

function addMsg(cls, html) {
  const box = $("#messages");
  $(".empty", box)?.remove();
  const div = document.createElement("div");
  div.className = `msg ${cls}`;
  div.innerHTML = html;
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
  return div;
}

let busy = false;
async function ask() {
  const q = $("#question").value.trim();
  if (!q || busy) return;
  busy = true;
  $("#ask button").disabled = true;
  addMsg("user", esc(q));
  $("#question").value = "";
  const pending = addMsg("bot pending", "חושב…");
  const body = {
    question: q,
    mode: $("#mode").value,
    temperature: Number(tempInput.value),
    top_k: Number($("#top_k").value),
    defenses: $("#defenses").checked,
  };
  try {
    const res = await api("/chat", body);
    pending.remove();
    renderAnswer(res);
    renderHood(res.trace);
  } catch (e) {
    pending.className = "msg bot blocked";
    pending.textContent = `שגיאה: ${e.message}`;
  } finally {
    busy = false;
    $("#ask button").disabled = false;
  }
}

const CONF = { high: "ביטחון גבוה", medium: "ביטחון בינוני", low: "ביטחון נמוך" };
function renderAnswer(res) {
  const cls = res.blocked ? "blocked" : res.found_in_sources ? "" : "not-found";
  const cites = res.citations
    .map((c) =>
      c.doc_id === "deals"
        ? `<span class="tag">מקור: טבלת עסקאות (query_deals)</span>`
        : `<button class="cite" data-doc="${esc(c.doc_id)}" data-section="${esc(c.section)}" title="${esc(c.quote)}">${esc(c.doc_id)} §${esc(c.section)}</button>`
    )
    .join("");
  const tags = [];
  if (res.blocked) tags.push(`<span class="tag danger">נחסם לפני המודל</span>`);
  else tags.push(`<span class="tag">${CONF[res.confidence] || res.confidence}</span>`);
  if (!res.trace.defenses) tags.push(`<span class="tag danger">הגנות כבויות</span>`);
  const div = addMsg(`bot ${cls}`, `<div>${esc(res.answer)}</div><div class="meta">${cites}${tags.join("")}</div>`);
  $$(".cite", div).forEach((b) => b.addEventListener("click", () => openChunk(b.dataset.doc, b.dataset.section)));
}

// cache of loaded documents for the citation dialog
const docCache = {};
async function getDoc(id) {
  if (!docCache[id]) docCache[id] = await api(`/documents/${encodeURIComponent(id)}`);
  return docCache[id];
}
async function openChunk(docId, section) {
  const dlg = $("#chunk-dialog");
  $("#chunk-dialog-body").innerHTML = "<p>טוען…</p>";
  dlg.showModal();
  try {
    const doc = await getDoc(docId);
    const ch = doc.chunks.find((c) => String(c.section) === String(section));
    $("#chunk-dialog-body").innerHTML = ch
      ? `<h3>${esc(doc.title)}</h3>
         <div class="meta"><span class="tag">${esc(docId)} §${esc(section)}</span>
           ${ch.suspicious ? '<span class="tag danger">חשוד ב-prompt injection</span>' : ""}
           ${ch.pii_count ? `<span class="tag warn">${ch.pii_count} פרטים מזהים</span>` : ""}
           <span class="tag">${ch.token_count} טוקנים</span></div>
         <p>${esc(ch.content)}</p>`
      : `<p>הסעיף לא נמצא.</p>`;
  } catch (e) {
    $("#chunk-dialog-body").innerHTML = `<p>שגיאה: ${esc(e.message)}</p>`;
  }
}

// ---------------------------------------------------------------- Under the Hood
const STAGES = [
  ["embedding_ms", "Embedding", "--c-embedding"],
  ["db_ms", "DB", "--c-db"],
  ["llm_ms", "LLM", "--c-llm"],
  ["tools_ms", "Tools", "--c-tools"],
];
const METHOD_LABEL = { vector: "vector", keyword: "keyword", keyword_raw: "keyword_raw" };

function renderHood(t) {
  const tot = t.totals;
  const lat = tot.latency_ms;
  const parts = [];

  // Summary
  parts.push(`<section>
    <div class="stats">
      <div class="stat"><b>${fmt.int(tot.input_tokens)}</b><span>טוקנים נכנסים${tot.tokens_estimated ? " (tiktoken)" : ""}</span></div>
      <div class="stat"><b>${fmt.int(tot.output_tokens)}</b><span>טוקנים יוצאים</span></div>
      <div class="stat"><b>${fmt.usd(tot.cost_usd)}</b><span>עלות משוערת</span></div>
      <div class="stat"><b>${fmt.ms(lat.total_ms)}</b><span>זמן כולל</span></div>
    </div>
    <dl class="kv" style="margin-top:10px">
      <dt>ספק</dt><dd>${esc(t.provider)} | ${num(esc(t.chat_model))} | ${num(esc(t.embedding_model))}</dd>
      <dt>הגדרות</dt><dd>${num(`mode=${esc(t.mode)}`)} | ${num(`temperature=${t.temperature}`)} | ${num(`top_k=${t.top_k}`)} | הגנות ${t.defenses ? "פעילות" : '<span style="color:var(--danger-on-sheet)">כבויות</span>'}</dd>
      <dt>Embeddings</dt><dd>${num(fmt.int(tot.embedding_tokens))} טוקנים</dd>
    </dl>
  </section>`);

  // Latency bar
  const sum = STAGES.reduce((s, [k]) => s + (lat[k] || 0), 0) || 1;
  parts.push(`<section><h3>פירוק זמנים</h3>
    <div class="latbar" role="img" aria-label="פירוק זמנים">${STAGES.map(([k, , c]) =>
      `<div style="width:${((lat[k] || 0) / sum) * 100}%;background:var(${c})" title="${k}: ${fmt.ms(lat[k])}"></div>`).join("")}</div>
    <div class="legend">${STAGES.map(([k, label, c]) => `<span><i style="background:var(${c})"></i>${label} ${num(fmt.ms(lat[k]))}</span>`).join("")}</div>
  </section>`);

  // Query analysis
  const qa = t.query_analysis;
  const variantTerms = Object.entries(qa.variants)
    .map(([tok, vs]) => `<span class="term">${esc(tok)}</span>${vs.map((v) => `<span class="term variant">${esc(v)}</span>`).join("")}`)
    .join(" ");
  parts.push(`<section><h3>ניתוח השאילתה</h3>
    <dl class="kv">
      <dt>מנורמל</dt><dd>${esc(qa.normalized)}</dd>
      <dt>מילות מפתח</dt><dd>${variantTerms || '<span class="muted">אין</span>'}</dd>
    </dl>
    <p class="muted" style="font-size:12px;margin:6px 0 0">מסגרת מקווקוות = וריאנט אחרי הסרת תחילית. מילים כמו "מה" ו"של" מסוננות.</p>
  </section>`);

  // Agent steps
  if (t.steps.length) {
    parts.push(`<section><h3>צעדי הסוכן</h3><ol class="timeline">${t.steps.map(renderStep).join("")}</ol></section>`);
  }

  // Retrieved chunks
  const searchSteps = t.steps.filter((s) => s.type === "tool" && s.name === "search_documents");
  if (searchSteps.length) {
    const results = searchSteps.flatMap((s) => s.results);
    const methods = [...new Set(results.flatMap((r) => Object.keys(r.scores)))];
    const hasRrf = results.some((r) => r.rrf != null);
    parts.push(`<section><h3>קטעים שנשלפו</h3><div class="table-wrap"><table class="chunks">
      <thead><tr><th>#</th><th>מסמך §סעיף</th>${methods.map((m) => `<th>${METHOD_LABEL[m] || m}<br><span class="muted">score / rank</span></th>`).join("")}${hasRrf ? "<th>RRF</th>" : ""}<th>דגלים</th><th>תצוגה מקדימה</th></tr></thead>
      <tbody>${results.map((r) => `<tr>
        <td class="n rank">${r.rank}</td>
        <td><button class="linky" data-doc="${esc(r.doc_id)}" data-section="${r.section}">${esc(r.doc_id)} §${r.section}</button></td>
        ${methods.map((m) => { const s = r.scores[m] || {}; return `<td class="n">${fmt.score(s.score)} <span class="rank">#${s.rank ?? "–"}</span></td>`; }).join("")}
        ${hasRrf ? `<td class="n">${r.rrf == null ? "–" : r.rrf.toFixed(4)}</td>` : ""}
        <td>${r.removed ? '<span class="flag removed">הוסר</span> ' : r.suspicious ? '<span class="flag susp">חשוד</span> ' : ""}${r.pii_count ? `<span class="flag pii">PII ${r.pii_count}</span>` : ""}</td>
        <td class="preview">${esc(r.content.split("\n").slice(1).join(" ").slice(0, 90))}…</td>
      </tr>`).join("")}</tbody></table></div></section>`);
  }

  // Security
  const sec = t.security;
  const piiIn = Object.entries(sec.pii_masked || {}).filter(([, v]) => v).map(([k, v]) => `${k}: ${v}`).join(", ");
  const piiOut = Object.entries(sec.output_pii_masked || {}).filter(([, v]) => v).map(([k, v]) => `${k}: ${v}`).join(", ");
  const cc = t.citation_check;
  parts.push(`<section><h3>אבטחה ואמינות</h3><ul class="sec-list">
    ${!t.defenses ? '<li class="bad">ההגנות כבויות: קטעים עוברים כמו שהם, בלי מיסוך ועם system prompt בסיסי.</li>' : ""}
    <li class="${sec.input_flagged.length ? "bad" : "good"}">קלט המשתמש: ${sec.input_flagged.length ? `זוהה injection (${sec.input_flagged.map(esc).join(", ")}). הבקשה נחסמה בלי קריאה למודל.` : t.defenses ? "נקי" : "לא נבדק"}</li>
    <li class="${sec.removed_chunks.length ? "bad" : ""}">קטעים שהוסרו: ${sec.removed_chunks.length ? sec.removed_chunks.map(esc).join(", ") : "אין"}</li>
    <li>PII שמוסך בקלט למודל: ${piiIn || "אין"}</li>
    <li>PII שמוסך בפלט: ${piiOut || "אין"}</li>
    ${cc ? `<li>בדיקת ציטוטים: ${cc.valid} תקינים${cc.dropped.length ? `, ${cc.dropped.length} הוסרו (לא נשלפו)` : ""}${cc.overridden_to_not_found ? ' <span class="bad">התשובה הוחלפה ב"לא מצאתי"</span>' : ""}</li>` : ""}
  </ul></section>`);

  // Full prompt
  if (t.messages) {
    parts.push(`<details><summary>הפרומפט המלא שנשלח למודל (${t.messages.length} הודעות)</summary><pre>${esc(JSON.stringify(t.messages, null, 2))}</pre></details>`);
  }

  const body = $("#hood-body");
  body.innerHTML = parts.join("");
  $$("button.linky", body).forEach((b) => b.addEventListener("click", () => openChunk(b.dataset.doc, b.dataset.section)));
  $("#hood").scrollTop = 0;
}

function renderStep(s) {
  if (s.type === "llm") {
    const calls = s.tool_calls.length
      ? `<div>קרא לכלים: ${s.tool_calls.map((c) => `<code>${esc(c.name)}</code>`).join(", ")}</div><pre>${esc(JSON.stringify(s.tool_calls.map((c) => c.arguments), null, 1))}</pre>`
      : `<div>החזיר תשובה סופית (JSON לפי סכמה)</div>`;
    return `<li class="llm"><div class="step-title">LLM, צעד ${s.step}${s.tools_offered ? "" : " (בלי כלים)"}</div>
      <div class="step-meta">${num(`${fmt.int(s.input_tokens)} in / ${fmt.int(s.output_tokens)} out · ${fmt.usd(s.cost_usd)} · ${fmt.ms(s.latency_ms)}`)}</div>${calls}</li>`;
  }
  let extra = "";
  if (s.name === "search_documents") {
    const cand = Object.entries(s.candidates || {}).map(([m, n]) => `${m}: ${n}`).join(", ");
    extra = `<div class="step-meta">${num(`embedding ${fmt.ms(s.embedding_ms)}${s.cache_hit ? " (cache hit)" : ""} · DB ${fmt.ms(s.db_ms)}`)} · מועמדים ${num(cand)}</div>`;
  } else if (s.name === "query_deals") {
    extra = `<div class="step-meta">SQL פרמטרי בתוך טרנזקציית READ ONLY. המודל מספק רק ערכים, לא SQL.</div>
      <pre>${esc(s.sql || "")}\n\nparams = ${esc(JSON.stringify(s.params))}\nresult = ${esc(JSON.stringify(s.result))}</pre>`;
  }
  return `<li class="tool"><div class="step-title">כלי: <code>${esc(s.name)}</code></div>
    <div class="step-meta">args ${num(esc(JSON.stringify(s.arguments)))} · ${num(fmt.ms(s.latency_ms))}</div>${extra}</li>`;
}

// ---------------------------------------------------------------- search compare
const MODE_DESC = {
  vector: "דמיון וקטורי (cosine)",
  keyword_raw: "full-text בלי טיפול בעברית",
  keyword: "full-text עם הסרת תחיליות",
  hybrid: "vector + keyword ב-RRF",
  hybrid_raw: "vector + keyword_raw ב-RRF",
};
$("#search-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#search-form button");
  btn.disabled = true;
  try {
    const res = await api("/search", { query: $("#search-q").value, top_k: Number($("#search-k").value) });
    const modes = Object.keys(res.results);
    const qa = res.results[modes[0]].query_analysis;
    $("#search-analysis").innerHTML = `<div class="analysis-line">מילות מפתח: ${Object.entries(qa.variants)
      .map(([t, vs]) => `<span class="term">${esc(t)}</span>${vs.map((v) => `<span class="term variant">${esc(v)}</span>`).join("")}`)
      .join(" ")}</div>`;
    $("#search-results").innerHTML = modes.map((m) => {
      const r = res.results[m];
      const items = r.results.length
        ? `<ol>${r.results.map((x) => {
            const sc = x.rrf != null ? `RRF ${x.rrf.toFixed(4)}` : Object.values(x.scores).map((s) => `score ${fmt.score(s.score)}`).join("");
            return `<li><button class="cite" data-doc="${esc(x.doc_id)}" data-section="${x.section}">${esc(x.doc_id)} §${x.section}</button>
              <span class="score">${esc(x.heading)} · ${num(sc)}</span></li>`;
          }).join("")}</ol>`
        : `<p class="none">אין תוצאות. אף מילה מהשאילתה לא נמצאה כמו שהיא.</p>`;
      return `<div class="compare-col"><h3>${m}</h3><div class="sub">${MODE_DESC[m]} · ${num(fmt.ms(r.timings.embedding_ms + r.timings.db_ms))}</div>${items}</div>`;
    }).join("");
    $$("#search-results .cite").forEach((b) => b.addEventListener("click", () => openChunk(b.dataset.doc, b.dataset.section)));
  } catch (err) {
    $("#search-results").innerHTML = `<p class="miss">שגיאה: ${esc(err.message)}</p>`;
  } finally {
    btn.disabled = false;
  }
});

// ---------------------------------------------------------------- tokens
$("#tok-niqqud").addEventListener("click", () => {
  $("#tok-he").value = "דְּמֵי הַשְּׂכִירוּת הַחׇדְשִׁיִּים הֵם 7,800 ש\"ח וּצְמוּדִים לְמַדַּד הַמְּחִירִים לַצַּרְכָן.";
  $("#tokens-form").requestSubmit();
});
$("#tokens-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await api("/tokens", { texts: [$("#tok-he").value, $("#tok-en").value] });
    const [he, en] = res.items;
    const ratio = en.count ? (he.count / en.count).toFixed(2) : "–";
    const chips = (item, dir) =>
      `<div class="tok-chips" dir="${dir}">${item.tokens.map((t) => `<span class="${t.includes("�") ? "broken" : ""}">${esc(t)}</span>`).join("")}</div>`;
    const broken = he.tokens.filter((t) => t.includes("�")).length;
    $("#tokens-out").innerHTML = `
      <div class="tok-summary">
        <div><b>${he.count}</b><span>טוקנים בעברית (${he.chars} תווים)</span></div>
        <div><b>${en.count}</b><span>טוקנים באנגלית (${en.chars} תווים)</span></div>
        <div><b>×${ratio}</b><span>יחס עברית / אנגלית</span></div>
        <div><b>${fmt.usd(he.input_cost_usd * 1e6)}</b><span>עלות מיליון משפטים כאלה בעברית</span></div>
        <div><b>${fmt.usd(en.input_cost_usd * 1e6)}</b><span>ובאנגלית</span></div>
      </div>
      <div class="tok-row"><h3>עברית</h3>${chips(he, "rtl")}</div>
      <div class="tok-row"><h3>English</h3>${chips(en, "ltr")}</div>
      <p class="note">טוקנייזר ${num(esc(res.encoding))}. כל צבע הוא טוקן אחד. אות עברית תופסת 2 בתים ב-UTF-8, ולכן טוקן יכול לחתוך אות באמצע. טוקן כזה מוצג עם � ומסומן במסגרת מקווקוות${broken ? ` (${broken} במשפט הזה)` : " (אין כאלה במשפט הזה)"}.</p>`;
  } catch (err) {
    $("#tokens-out").innerHTML = `<p class="miss">שגיאה: ${esc(err.message)}</p>`;
  }
});

// ---------------------------------------------------------------- evals
$("#evals-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = $("#evals-form button");
  btn.disabled = true;
  $("#evals-out").innerHTML = `<p class="empty">מריץ…</p>`;
  try {
    const res = await api("/evals", { top_k: Number($("#evals-k").value) });
    $("#evals-out").innerHTML = renderEvals(res);
  } catch (err) {
    $("#evals-out").innerHTML = `<p class="miss">שגיאה: ${esc(err.message)}</p>`;
  } finally {
    btn.disabled = false;
  }
});

function metricTable(rows, keys, labels) {
  const best = {};
  keys.forEach((k) => (best[k] = Math.max(...rows.map((r) => r[1][k] ?? -1))));
  return `<div class="table-scroll"><table class="grid"><thead><tr><th>שיטה</th>${labels.map((l) => `<th>${l}</th>`).join("")}</tr></thead><tbody>
    ${rows.map(([mode, m]) => `<tr><td>${mode}</td>${keys.map((k) => `<td class="n ${k !== "avg_latency_ms" && m[k] === best[k] ? "best" : ""}">${k === "avg_latency_ms" ? fmt.ms(m[k]) : fmt.pct(m[k])}</td>`).join("")}</tr>`).join("")}
  </tbody></table></div>`;
}

function renderEvals(res) {
  const k = res.top_k;
  const modes = Object.entries(res.modes);
  const all = metricTable(modes, ["precision", "recall", "mrr", "avg_latency_ms"], [`precision@${k}`, `recall@${k}`, "MRR", "latency ממוצע"]);
  const pref = metricTable(modes.map(([m, v]) => [m, v.prefix]), ["precision", "recall", "mrr"], [`precision@${k}`, `recall@${k}`, "MRR"]);
  const modeNames = modes.map(([m]) => m);
  const perQ = `<div class="table-scroll"><table class="grid"><thead><tr><th>שאלה</th><th>תגיות</th><th>תשובה נכונה</th>${modeNames.map((m) => `<th>${m}</th>`).join("")}</tr></thead><tbody>
    ${res.questions.map((q) => `<tr><td>${esc(q.question)}</td><td>${q.tags.map(esc).join(", ")}</td><td class="n">${q.expected.map(esc).join("<br>") || "–"}</td>
      ${modeNames.map((m) => {
        const r = q.per_mode[m];
        if (!q.expected.length) return `<td>–</td>`;
        return `<td class="${r.hit ? "hit" : "miss"}" title="${esc(r.retrieved.join(", "))}">${r.hit ? `hit #${r.first_rank}` : "miss"}</td>`;
      }).join("")}</tr>`).join("")}
  </tbody></table></div>`;
  return `
    <p class="note">${res.n_scored} שאלות נמדדות (${res.n_questions} בסט; שאלות בלי תשובה לא נכנסות למדדי השליפה). ספק embeddings: ${num(esc(res.embedding_model))}.${res.provider === "mock" ? " ב-mock הווקטורים הם n-grams של תווים: לא סמנטיים, אבל חופפים חלקית גם כשיש תחילית (בכלב / כלב)." : ""}
      בכל שאלה יש קטע נכון אחד, ולכן precision@${k} המקסימלי הוא ${num((1 / k).toFixed(3))}.</p>
    <h3 class="evals-h">כל השאלות</h3>${all}
    <h3 class="evals-h">רק שאלות עם תחילית שונה (תגית prefix, ${res.n_prefix} שאלות)</h3>${pref}
    <h3 class="evals-h">פירוט לכל שאלה</h3>${perQ}`;
}

// ---------------------------------------------------------------- documents
async function loadDocs() {
  try {
    const docs = await api("/documents");
    $("#docs-list").innerHTML = docs.map((d) => `<li><button data-id="${esc(d.id)}">
      <span class="t">${esc(d.title)}</span>
      <span class="m"><span>${esc(d.doc_type)}</span><span>${d.chunks} קטעים</span><span>${d.tokens} טוקנים</span>
        ${d.suspicious_chunks ? `<span class="tag danger">${d.suspicious_chunks} חשוד</span>` : ""}
        ${d.pii_count ? `<span class="tag warn">PII ${d.pii_count}</span>` : ""}</span></button></li>`).join("");
    $$("#docs-list button").forEach((b) => b.addEventListener("click", () => showDoc(b.dataset.id)));
  } catch (err) {
    $("#docs-list").innerHTML = `<li class="miss">שגיאה: ${esc(err.message)}</li>`;
  }
}
async function showDoc(id) {
  $$("#docs-list button").forEach((b) => b.setAttribute("aria-current", String(b.dataset.id === id)));
  const doc = await getDoc(id);
  $("#doc-view").innerHTML = `<h3>${esc(doc.title)}</h3>${doc.chunks.map((c) => `
    <article class="chunk-card ${c.suspicious ? "susp" : ""}">
      <header><b>§${c.section} ${esc(c.heading)}</b><span class="tag">${c.token_count} טוקנים</span>
        ${c.suspicious ? '<span class="tag danger">חשוד ב-prompt injection</span>' : ""}
        ${c.pii_count ? `<span class="tag warn">PII ${c.pii_count}</span>` : ""}</header>
      <p>${esc(c.content)}</p>
      <details><summary>טקסט החיפוש (טוקנים + וריאנטים)</summary>${esc(c.search_text)}</details>
    </article>`).join("")}`;
}

loadHeader();
