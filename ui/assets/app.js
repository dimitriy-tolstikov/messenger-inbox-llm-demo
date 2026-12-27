import "./style.css";
import {
  ChatThread,
  CHAT_INITIAL_LIMIT,
  CHAT_PAGE_LIMIT,
  chatDebugLog,
  chatScrollLog,
  chatScrollLogEnabled,
  loadChatScrollState,
  saveChatScrollState,
} from "./chat_thread.js";
import {
  applyDisplayPrefs,
  bindDisplayPrefsForm,
  DISPLAY_PREF_DEFAULTS,
  loadDisplayPrefs,
  renderDisplayPrefsFields,
  readDisplayPrefsFromForm,
  saveDisplayPrefs,
} from "./display_prefs.js";
import { renderMarkdown } from "./markdown.js";
import { ChatVoiceController, chatVoiceLogEnabled, isVoiceMessage, voiceMessageBodyHtml } from "./chat_voice.js";
import {
  applyChatUnreadBadges,
  applyReadBaseline,
  chatReadCursor,
  ensureChatNavUnreadBadge,
  formatUnreadCount,
  loadChatReadCursors,
  markChatReadCursor,
} from "./chat_unread.js";

const TOKEN_KEY = "inbox_ui_token";

/** Порядок = приоритет в UI (синхронно с assistant/web_chat_channels.py). */
const CHAT_CHANNELS = [
  { slug: "general", title: "AI-агент", desc: "Свободный чат с opencode-воркером" },
  { slug: "sales", title: "Продажи", desc: "Чат с контекстом инбокса и метрик" },
];
const CHAT_SLUGS = new Set(CHAT_CHANNELS.map((c) => c.slug));
const CHAT_SLUG_LIST = CHAT_CHANNELS.map((c) => c.slug);
const DEFAULT_CHAT_SLUG = "general";
/** Сколько новых сообщений накапливается, прежде чем открыть чат на первом непрочитанном. */
const CHAT_NEW_JUMP_THRESHOLD = 10;
let currentChatSlug = DEFAULT_CHAT_SLUG;
let chatUnreadPollTimer = null;

function chatScrollStorageKey() {
  return `inbox_chat_scroll_v1:${currentChatSlug}`;
}

function chatChannelQuery(extra = "") {
  const base = `channel=${encodeURIComponent(currentChatSlug)}`;
  return extra ? `${base}&${extra}` : base;
}

function chatMetaForSlug(slug) {
  return CHAT_CHANNELS.find((c) => c.slug === slug) || CHAT_CHANNELS[0];
}

function token() {
  // Запрос через портал-SSO (флаг ставит бэкенд при наличии гейтвейного заголовка):
  // токен не нужен, бэкенд авторизует по X-Auth-User-Id. Плейсхолдер — чтобы
  // проверки !token() в бутстрапе/поллерах не показывали гейт.
  if (window.__PORTAL_GATEWAY_SSO__) return sessionStorage.getItem(TOKEN_KEY) || "gateway-sso";
  return sessionStorage.getItem(TOKEN_KEY) || "";
}

function setToken(value) {
  if (value) sessionStorage.setItem(TOKEN_KEY, value);
  else sessionStorage.removeItem(TOKEN_KEY);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (token()) headers.Authorization = `Bearer ${token()}`;
  const res = await fetch(path, { ...options, headers });
  if (res.status === 401) {
    setToken("");
    showGate();
    throw new Error("unauthorized");
  }
  const text = await res.text();
  let body = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    body = text;
  }
  if (!res.ok) {
    const detail = body?.detail ?? res.statusText;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return body;
}

function showGate() {
  document.getElementById("gate").classList.remove("hidden");
  document.getElementById("app").classList.add("hidden");
}

function showApp() {
  document.getElementById("gate").classList.add("hidden");
  document.getElementById("app").classList.remove("hidden");
}

let lastAgentsCount = 0;

function setAgentBadge(busy, agentsCount = null) {
  const el = document.getElementById("agent-badge");
  if (agentsCount != null) lastAgentsCount = agentsCount;
  if (!el) return;
  el.textContent = busy
    ? `агент занят${lastAgentsCount ? ` (${lastAgentsCount})` : ""}`
    : "агент свободен";
  el.classList.toggle("busy", busy);
  el.classList.toggle("free", !busy);
  el.dataset.busy = busy ? "1" : "0";
}

/** Таймер работы агента: «12с» / «01:23» / «1:02:03». */
function formatElapsedClient(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  if (total < 60) return `${total}с`;
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const mm = h ? String(m).padStart(2, "0") : String(m).padStart(2, "0");
  return h ? `${h}:${mm}:${String(s).padStart(2, "0")}` : `${mm}:${String(s).padStart(2, "0")}`;
}

function elapsedHtml(startedAt, fallbackS = null) {
  const attrs = startedAt
    ? ` data-started-at="${Number(startedAt)}"`
    : ` data-elapsed-s="${Number(fallbackS) || 0}"`;
  const label = startedAt
    ? formatElapsedClient(Date.now() / 1000 - Number(startedAt))
    : formatElapsedClient(fallbackS || 0);
  return `<time class="agent-elapsed" datetime="" title="Время работы над задачей"${attrs}>⏱ ${escapeHtml(label)}</time>`;
}

/** Локальный тик таймеров раз в секунду (без запросов к серверу). */
setInterval(() => {
  const now = Date.now() / 1000;
  document.querySelectorAll("[data-started-at]").forEach((el) => {
    const start = Number(el.getAttribute("data-started-at"));
    if (start) el.textContent = `⏱ ${formatElapsedClient(now - start)}`;
  });
}, 1000);

/** Fallback: разобрать склеенный progress-текст в псевдо-агентов по шапкам ⏳. */
function parseAgentsFromProgress(text) {
  const raw = String(text || "");
  if (!raw.trim()) return [];
  const blocks = [];
  let current = null;
  for (const line of raw.split("\n")) {
    if (line.startsWith("⏳")) {
      if (current) blocks.push(current);
      const match = line.match(/\[(.+?)\]\s+(\S+)\s+·\s+(\S+)/);
      current = {
        worker_key: match?.[2] || "?",
        kind_label: match?.[1] || null,
        model: match?.[3] || null,
        channel_slug: null,
        started_at: null,
        elapsed_s: null,
        progress: line,
      };
    } else if (current) {
      current.progress += "\n" + line;
    }
  }
  if (current) blocks.push(current);
  return blocks;
}

function normalizeAgents(data) {
  if (Array.isArray(data?.agents) && data.agents.length) return data.agents;
  return parseAgentsFromProgress(data?.agent_progress || data?.progress || "");
}

/** Агент относится к подразделу: явный канал, либо неизвестный канал → только «general». */
function agentMatchesChannel(agent, slug) {
  if (agent.channel_slug) return agent.channel_slug === slug;
  return slug === "general";
}

function progressBubbleHtml(text) {
  const raw = (text || "").trim() || "⏳ Агент работает…";
  // Построчный автомат: текст рассуждения/ответа может содержать пустые строки
  // (абзацы), прежний split("\n\n") терял всё после первого пустого разделителя.
  // Несколько воркеров склеиваются в agentd_state через "\n\n" — у каждого своя шапка ⏳.
  const heads = [];
  const parts = [];
  let mode = null; // "tool" | "thinking" | "assistant"
  let buf = [];
  const flush = () => {
    const body = buf.join("\n").trim();
    buf = [];
    if (!body || !mode) return;
    if (mode === "tool") {
      parts.push(`<pre class="chat-progress-text">${escapeHtml(body)}</pre>`);
    } else if (mode === "thinking") {
      parts.push(
        `<div class="chat-progress-section chat-progress-section--thinking"><span class="muted">Рассуждение</span><pre class="chat-progress-text">${escapeHtml(body)}</pre></div>`,
      );
    } else {
      parts.push(
        `<div class="chat-progress-section chat-progress-section--assistant"><span class="muted">Ответ</span><pre class="chat-progress-text">${escapeHtml(body)}</pre></div>`,
      );
    }
  };
  for (const line of raw.split("\n")) {
    if (line.startsWith("⏳")) {
      flush();
      mode = null;
      heads.push(line.trim());
      continue;
    }
    if (line.startsWith("💭 Рассуждение:")) {
      flush();
      mode = "thinking";
      const rest = line.replace(/^💭 Рассуждение:\s?/, "");
      if (rest.trim()) buf.push(rest);
      continue;
    }
    if (line.startsWith("✍️ Ответ:")) {
      flush();
      mode = "assistant";
      const rest = line.replace(/^✍️ Ответ:\s?/, "");
      if (rest.trim()) buf.push(rest);
      continue;
    }
    if (line.startsWith("🔧")) {
      if (mode !== "tool") {
        flush();
        mode = "tool";
      }
      buf.push(line);
      continue;
    }
    if (mode) buf.push(line);
  }
  flush();
  if (localStorage.getItem("inbox_progress_debug") === "1") {
    console.debug("[progress]", { heads, parts: parts.length, len: raw.length, raw });
  }
  if (!parts.length && !heads.length) {
    return `<pre class="chat-progress-text">${escapeHtml(raw)}</pre>`;
  }
  const headHtml = (heads.length ? heads : ["⏳ Агент работает…"])
    .map((h) => `<p class="muted chat-progress-status">${escapeHtml(h)}</p>`)
    .join("");
  return headHtml + parts.join("");
}

function renderStub(title, note) {
  return `<div class="panel"><h2>${title}</h2><p class="muted">${note}</p></div>`;
}

const VACANCY_STATUS_LABELS = {
  pending: "Ожидают",
  processing: "В работе",
  done: "Готово",
  skipped: "Пропущено",
  failed: "Ошибка",
};

const VACANCY_STATUS_ORDER = [
  "pending",
  "processing",
  "done",
  "skipped",
  "failed",
];

function summaryField(lines, prefix) {
  const line = (lines || []).find((l) => l.startsWith(prefix));
  if (!line) return null;
  const sep = line.indexOf(": ");
  return sep === -1 ? line : line.slice(sep + 2);
}

function renderStatsTable(rows) {
  const body = rows
    .map(
      ([label, value]) =>
        `<tr><th scope="row">${escapeHtml(label)}</th><td class="num">${escapeHtml(value)}</td></tr>`,
    )
    .join("");
  return `<div class="table-shell table-shell--compact"><table class="stats ui-table"><tbody>${body}</tbody></table></div>`;
}

function formatTokenCount(n) {
  const num = Math.max(0, Number(n) || 0);
  if (num >= 1_000_000) {
    const text = (num / 1_000_000).toFixed(2).replace(/\.?0+$/, "");
    return `${text}M`;
  }
  if (num >= 10_000) {
    const text = (num / 1_000).toFixed(1).replace(/\.0$/, "");
    return `${text}K`;
  }
  return num.toLocaleString("ru-RU");
}

function formatUsageTokenPair(inputTokens, outputTokens, tokensUnknown) {
  if (tokensUnknown) return "н/д";
  return `↓${formatTokenCount(inputTokens)} / ↑${formatTokenCount(outputTokens)}`;
}

function formatUsageCachePair(cacheRead, cacheWrite) {
  const r = Number(cacheRead) || 0;
  const w = Number(cacheWrite) || 0;
  if (!r && !w) return "—";
  return `${formatTokenCount(r)}/${formatTokenCount(w)}`;
}

function formatCategoryUsageCell(row) {
  const events = row.event_count ?? 0;
  const allUnknown = row.tokens_unknown_count === events;
  const cache = formatUsageCachePair(row.cache_read_tokens, row.cache_write_tokens);
  if (allUnknown) {
    const base = `${events} × н/д`;
    return cache !== "—" ? `${base} · кэш ${cache}` : base;
  }
  const tok = formatUsageTokenPair(row.input_tokens, row.output_tokens, false);
  return `${tok} · кэш ${cache} (${events})`;
}

let usagePeriod = "today";
let usageEventsOffset = 0;
const USAGE_PAGE_LIMIT = 50;

function renderUsage(data) {
  const agg = data.aggregate || {};
  const period = data.period || "today";
  const periodLabel = data.period_label || period;
  const categories = data.categories || [];
  const eventsMeta = data.events || { items: [], total: 0, limit: USAGE_PAGE_LIMIT, offset: 0 };

  const totalRows = [
    ["Период", periodLabel],
    ["Событий", String(agg.event_count ?? 0)],
    [
      "Токены",
      agg.event_count
        ? formatUsageTokenPair(agg.input_tokens, agg.output_tokens, agg.tokens_unknown_count === agg.event_count)
        : "—",
    ],
  ];
  if (agg.cache_read_tokens || agg.cache_write_tokens) {
    totalRows.push([
      "Кэш",
      `чтение ${formatTokenCount(agg.cache_read_tokens)} · запись ${formatTokenCount(agg.cache_write_tokens)}`,
    ]);
  }
  if (agg.tokens_unknown_count) {
    totalRows.push(["Без счётчиков", String(agg.tokens_unknown_count)]);
  }

  const catRows = categories
    .map((row) => {
      const tok = formatCategoryUsageCell(row);
      return `<tr><td>${escapeHtml(row.label)}</td><td class="num">${escapeHtml(tok)}</td></tr>`;
    })
    .join("");
  const catTable = categories.length
    ? `<div class="table-shell table-shell--compact"><table class="ui-table"><thead><tr><th>Канал</th><th>↓ / ↑ / кэш (событий)</th></tr></thead><tbody>${catRows}</tbody></table></div>`
    : `<p class="muted">За период записей по каналам нет.</p>`;

  const eventItems = eventsMeta.items || [];
  const eventBody = eventItems.length
    ? eventItems
        .map((ev) => {
          const ts = (ev.created_at || "").slice(0, 16).replace("T", " ");
          const cache =
            ev.cache_read_tokens || ev.cache_write_tokens
              ? `${formatTokenCount(ev.cache_read_tokens || 0)}/${formatTokenCount(ev.cache_write_tokens || 0)}`
              : "—";
          return `<tr>
            <td class="nowrap">${escapeHtml(ts || "—")}</td>
            <td>${escapeHtml(ev.category_label || ev.category || "—")}</td>
            <td class="clip">${escapeHtml(ev.provider || "—")}</td>
            <td class="clip">${escapeHtml(ev.model || "—")}</td>
            <td class="num">${escapeHtml(formatUsageTokenPair(ev.input_tokens, ev.output_tokens, ev.tokens_unknown))}</td>
            <td class="num">${escapeHtml(cache)}</td>
            <td>${escapeHtml(ev.outcome || "—")}</td>
            <td class="num">${ev.duration_ms != null ? escapeHtml(String(ev.duration_ms)) : "—"}</td>
          </tr>`;
        })
        .join("")
    : `<tr><td colspan="8" class="muted">Нет событий за выбранный период.</td></tr>`;

  const eventsTable = `<table class="ui-table"><thead><tr>
    <th>Время</th><th>Канал</th><th>Провайдер</th><th>Модель</th>
    <th>↓ / ↑</th><th>Кэш ↓/↑</th><th>Исход</th><th>мс</th>
  </thead><tbody>${eventBody}</tbody></table>`;

  const pagMeta = {
    total: eventsMeta.total ?? 0,
    limit: eventsMeta.limit ?? USAGE_PAGE_LIMIT,
    offset: eventsMeta.offset ?? 0,
    tab: "usage",
  };

  const emptyHint =
    agg.event_count === 0
      ? `<p class="muted usage-hint">Журнал ходов харнес-воркера и генераций подсказок этого демо.</p>`
      : "";

  return `
    <div class="panel usage-panel">
      ${emptyHint}
      <div class="queue-tabs usage-period-tabs" role="tablist" aria-label="Период учёта">
        <button type="button" class="queue-tab ${period === "today" ? "active" : ""}" data-usage-period="today">Сегодня</button>
        <button type="button" class="queue-tab ${period === "48h" ? "active" : ""}" data-usage-period="48h">48 часов</button>
      </div>
      <div class="queues-summary-row">
        <section class="stats-block stats-block--grow">
          <h3>Итого</h3>
          ${renderStatsTable(totalRows)}
        </section>
        <section class="stats-block stats-block--grow">
          <h3>По каналам</h3>
          ${catTable}
        </section>
      </div>
      <h3 class="usage-events-title">Журнал событий</h3>
      ${wrapDataTable(pagMeta, "", eventsTable)}
    </div>`;
}

function bindUsageView() {
  document.querySelectorAll("[data-usage-period]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = btn.getAttribute("data-usage-period");
      if (!p || p === usagePeriod) return;
      usagePeriod = p;
      usageEventsOffset = 0;
      refreshUsageView().catch((e) => alert(e.message));
    });
  });
  document.querySelectorAll('[data-page-tab="usage"][data-page-action]').forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.disabled) return;
      const off = Number(btn.getAttribute("data-page-offset"));
      if (Number.isNaN(off)) return;
      usageEventsOffset = Math.max(0, off);
      refreshUsageView().catch((e) => alert(e.message));
    });
  });
}

async function refreshUsageView() {
  const q = new URLSearchParams({
    period: usagePeriod,
    limit: String(USAGE_PAGE_LIMIT),
    offset: String(usageEventsOffset),
  });
  const data = await api(`/api/usage?${q}`);
  usagePeriod = data.period || usagePeriod;
  usageEventsOffset = data.events?.offset ?? usageEventsOffset;
  const main = document.getElementById("main");
  main.innerHTML = renderUsage(data);
  bindUsageView();
}

async function loadUsageView() {
  usageEventsOffset = 0;
  await refreshUsageView();
}

function renderQueues(data) {
  const vq = data.vacancy_queue || {};
  const lines = data.summary_lines || [];
  const agentDetail = summaryField(lines, "Агент:") ?? (data.agent_busy ? "занят" : "свободен");
  const tokensDetail = summaryField(lines, "Токены");

  const overviewRows = [
    ["Агент", agentDetail],
    ["Токены (сегодня)", tokensDetail ?? "—"],
    ["Сообщения в очереди", String(vq.pending ?? 0)],
    ["Сообщения в работе", String(vq.processing ?? 0)],
    ["Подсказки создано", String(data.apply_attention_pending ?? 0)],
    ["Открытые диалоги", String(data.tasks_active ?? 0)],
    ["События без обработки", String(data.inbox_unprocessed ?? 0)],
    ["Требуют внимания", String(data.reminders_pending ?? 0)],
    ["Воркеры (активные)", String(data.scheduled_jobs_active ?? 0)],
  ];

  const vqTotal = VACANCY_STATUS_ORDER.reduce((sum, s) => sum + (vq[s] ?? 0), 0);

  const vqBody = VACANCY_STATUS_ORDER.map((status) => {
    const label = VACANCY_STATUS_LABELS[status] || status;
    return `<tr><th scope="row">${escapeHtml(label)}</th><td class="num">${vq[status] ?? 0}</td></tr>`;
  }).join("");
  const vqTable = `<div class="table-shell table-shell--compact"><table class="stats ui-table"><tbody>${vqBody}<tr class="stats-row-total"><th scope="row">Всего в таблице</th><td class="num">${vqTotal}</td></tr></tbody></table></div>`;

  return `
    <div class="panel">
    <div class="queues-summary-row">
      <section class="stats-block stats-block--grow">
        <h3>Общая сводка</h3>
        ${renderStatsTable(overviewRows)}
        <p class="usage-summary-link"><button type="button" class="link" data-goto-view="usage">Подробнее о токенах →</button></p>
      </section>
      <section class="stats-block stats-block--compact">
        <h3>Очередь сообщений</h3>
        ${vqTable}
      </section>
    </div>
    <div class="queue-tabs" role="tablist">
      <button type="button" class="queue-tab active" data-queue-tab="vacancy">Сообщения</button>
      <button type="button" class="queue-tab" data-queue-tab="apply">Подсказки</button>
      <button type="button" class="queue-tab" data-queue-tab="inbox">События</button>
      <button type="button" class="queue-tab" data-queue-tab="tasks">Диалоги</button>
      <button type="button" class="queue-tab" data-queue-tab="reminders">Внимание</button>
      <button type="button" class="queue-tab" data-queue-tab="schedule">Воркеры</button>
    </div>
    <div id="queue-detail" class="queue-detail"><p class="muted">Загрузка таблицы…</p></div>
    </div>`;
}

const VACANCY_STATUS_FILTER = [
  { value: "", label: "Все" },
  ...VACANCY_STATUS_ORDER.map((s) => ({
    value: s,
    label: VACANCY_STATUS_LABELS[s] || s,
  })),
];

const TASK_STATUS_FILTER = [
  { value: "", label: "Активные" },
  { value: "new", label: "новые" },
  { value: "in_progress", label: "в работе" },
  { value: "done", label: "готово" },
  { value: "cancelled", label: "отменено" },
  { value: "all", label: "все" },
];

const REMINDER_STATUS_FILTER = [
  { value: "", label: "Открытые" },
  { value: "pending", label: "ожидают" },
  { value: "sent", label: "отправлено" },
  { value: "done", label: "готово" },
  { value: "cancelled", label: "отменено" },
  { value: "all", label: "все" },
];

let queueTab = "vacancy";
let vacancyFilter = "";
let vacancySort = "processed";
let tasksFilter = "";
let remindersFilter = "";

const QUEUE_PAGE_SIZE = 25;

/** @type {Record<string, { offset: number, limit: number }>} */
const queuePage = {
  vacancy: { offset: 0, limit: QUEUE_PAGE_SIZE },
  apply: { offset: 0, limit: QUEUE_PAGE_SIZE },
  inbox: { offset: 0, limit: QUEUE_PAGE_SIZE },
  tasks: { offset: 0, limit: QUEUE_PAGE_SIZE },
  reminders: { offset: 0, limit: QUEUE_PAGE_SIZE },
  schedule: { offset: 0, limit: QUEUE_PAGE_SIZE },
};

function queuePageMeta(data, tab) {
  const st = queuePage[tab] || { offset: 0, limit: QUEUE_PAGE_SIZE };
  const total = data.total ?? (data.items || []).length;
  const limit = data.limit ?? st.limit;
  const offset = data.offset ?? st.offset;
  return { total, limit, offset, tab };
}

/** Компонент пагинации (верх/низ таблицы — один и тот же HTML). */
function renderPagination(meta, position) {
  const { total, limit, offset, tab } = meta;
  const pageCount = Math.max(1, Math.ceil(total / limit) || 1);
  const page = Math.min(pageCount, Math.floor(offset / limit) + 1);
  const from = total === 0 ? 0 : offset + 1;
  const to = Math.min(offset + limit, total);
  const prevOff = Math.max(0, offset - limit);
  const nextOff = offset + limit;
  const prevDisabled = offset <= 0;
  const nextDisabled = offset + limit >= total;
  return `
    <nav class="pagination pagination--${position}" aria-label="Страницы таблицы" data-pagination="${escapeHtml(tab)}">
      <button type="button" class="btn-sm pagination-btn" data-page-action="prev" data-page-tab="${escapeHtml(tab)}" data-page-offset="${prevOff}" ${prevDisabled ? "disabled" : ""}>← Назад</button>
      <span class="pagination-meta">${from}–${to} из ${total} · ${page} / ${pageCount}</span>
      <button type="button" class="btn-sm pagination-btn" data-page-action="next" data-page-tab="${escapeHtml(tab)}" data-page-offset="${nextOff}" ${nextDisabled ? "disabled" : ""}>Вперёд →</button>
    </nav>`;
}

function wrapDataTable(meta, toolbarHtml, tableHtml) {
  const pagTop = renderPagination(meta, "top");
  const pagBottom = renderPagination(meta, "bottom");
  const tableWrapped = `<div class="table-shell">${tableHtml}</div>`;
  return `
    <div class="data-table">
      ${toolbarHtml || ""}
      ${pagTop}
      ${tableWrapped}
      ${pagBottom}
    </div>`;
}

function vacancyProcessedAt(row) {
  if (!["done", "skipped", "failed"].includes(row.status)) {
    return "—";
  }
  return row.updated_at || "—";
}

const VACANCY_SORT_FILTER = [
  { value: "processed", label: "обработана ↓" },
  { value: "hh_created", label: "hh created ↓" },
];

function renderVacancyTable(data, meta) {
  const rows = (data.items || [])
    .map((row) => {
      const id = row.hh_vacancy_id;
      const skipBtn =
        row.status === "pending" || row.status === "processing"
          ? `<button type="button" class="btn-sm" data-skip-vacancy="${id}">skip</button>`
          : "";
      const note = (row.note || "").trim();
      return `<tr>
        <td><a href="${escapeHtml(row.url)}" target="_blank" rel="noopener">${id}</a></td>
        <td>${escapeHtml(row.source || "—")}</td>
        <td>${escapeHtml(row.status)}</td>
        <td class="clip" title="${escapeHtml(note)}">${escapeHtml(note || "—")}</td>
        <td class="clip">${escapeHtml(row.vacancy_name || "—")}</td>
        <td class="clip">${escapeHtml(row.employer_name || "—")}</td>
        <td>${escapeHtml(row.hh_created_at || "—")}</td>
        <td>${escapeHtml(vacancyProcessedAt(row))}</td>
        <td>${skipBtn}</td>
      </tr>`;
    })
    .join("");
  const filters = VACANCY_STATUS_FILTER.map(
    (f) =>
      `<option value="${escapeHtml(f.value)}"${f.value === vacancyFilter ? " selected" : ""}>${escapeHtml(f.label)}</option>`,
  ).join("");
  const sortOpts = VACANCY_SORT_FILTER.map(
    (f) =>
      `<option value="${escapeHtml(f.value)}"${f.value === vacancySort ? " selected" : ""}>${escapeHtml(f.label)}</option>`,
  ).join("");
  return wrapDataTable(
    meta,
    `<div class="queue-toolbar">
      <label>Статус <select id="vacancy-status-filter">${filters}</select></label>
      <label>Сортировка <select id="vacancy-sort-filter">${sortOpts}</select></label>
    </div>`,
    `<table class="ui-table"><thead><tr>
      <th>ID</th><th>Канал</th><th>Статус</th><th>Заметка</th><th>Сообщение</th><th>Клиент</th><th>Создано</th><th>Обработана</th><th></th>
    </tr></thead><tbody>${rows || `<tr><td colspan="9" class="muted">Пусто</td></tr>`}</tbody></table>`,
  );
}

function renderApplyTable(data, meta) {
  const rows = (data.items || [])
    .map(
      (row) => `<tr>
        <td>${row.id}</td>
        <td>${escapeHtml(row.status)}</td>
        <td>${escapeHtml(row.state || "—")}</td>
        <td><a href="https://hh.ru/vacancy/${row.hh_vacancy_id}" target="_blank" rel="noopener">${row.hh_vacancy_id}</a></td>
        <td class="clip">${escapeHtml(row.error_preview || "—")}</td>
        <td>${escapeHtml(row.updated_at || "—")}</td>
      </tr>`,
    )
    .join("");
  return wrapDataTable(
    meta,
    "",
    `<table class="ui-table"><thead><tr>
      <th>#</th><th>Статус</th><th>Провайдер</th><th>Диалог</th><th>Подсказка</th><th>Создано</th>
    </tr></thead><tbody>${rows || `<tr><td colspan="6" class="muted">Пусто</td></tr>`}</tbody></table>`,
  );
}

function renderInboxTable(data, meta) {
  const rows = (data.items || [])
    .map((row) => {
      const markBtn = row.processed
        ? "✓"
        : `<button type="button" class="btn-sm" data-mark-inbox="${row.id}">готово</button>`;
      return `<tr>
        <td>${row.id}</td>
        <td>${row.processed ? "✓" : "○"}</td>
        <td>${escapeHtml(row.source || "?")}</td>
        <td class="clip">${escapeHtml(row.text_preview || "")}</td>
        <td>${markBtn}</td>
      </tr>`;
    })
    .join("");
  return wrapDataTable(
    meta,
    "",
    `<table class="ui-table"><thead><tr>
      <th>#</th><th></th><th>source</th><th>текст</th><th></th>
    </tr></thead><tbody>${rows || `<tr><td colspan="5" class="muted">Пусто</td></tr>`}</tbody></table>`,
  );
}

function taskActionButtons(row) {
  if (row.status === "done" || row.status === "cancelled") return "";
  const parts = [];
  if (row.status === "new") {
    parts.push(
      `<button type="button" class="btn-sm" data-task-status="${row.id}" data-task-status-value="in_progress">в работу</button>`,
    );
  }
  parts.push(
    `<button type="button" class="btn-sm" data-task-status="${row.id}" data-task-status-value="done">готово</button>`,
  );
  return parts.join(" ");
}

function renderTasksTable(data, meta) {
  const rows = (data.items || [])
    .map(
      (row) => `<tr>
        <td>${row.id}</td>
        <td>${escapeHtml(row.status)}</td>
        <td class="clip">${escapeHtml(row.title || "")}</td>
        <td>${escapeHtml(row.project || "—")}</td>
        <td>${escapeHtml(row.due_at || "—")}</td>
        <td>${escapeHtml(row.start_at || "—")}</td>
        <td class="clip muted">${escapeHtml(row.notes_preview || "")}</td>
        <td>${taskActionButtons(row)}</td>
      </tr>`,
    )
    .join("");
  const filters = TASK_STATUS_FILTER.map(
    (f) =>
      `<option value="${escapeHtml(f.value)}"${f.value === tasksFilter ? " selected" : ""}>${escapeHtml(f.label)}</option>`,
  ).join("");
  return wrapDataTable(
    meta,
    `<div class="queue-toolbar">
      <label>Статус <select id="tasks-status-filter">${filters}</select></label>
    </div>`,
    `<table class="ui-table"><thead><tr>
      <th>#</th><th>этап</th><th>клиент</th><th>канал</th><th>этап воронки</th><th>создан</th><th>последнее сообщение</th><th></th>
    </tr></thead><tbody>${rows || `<tr><td colspan="8" class="muted">Пусто</td></tr>`}</tbody></table>`,
  );
}

function reminderActionButtons(row) {
  if (row.status === "done" || row.status === "cancelled") return "";
  return `<button type="button" class="btn-sm" data-reminder-status="${row.id}" data-reminder-status-value="done">готово</button>
    <button type="button" class="btn-sm" data-reminder-status="${row.id}" data-reminder-status-value="cancelled">отмена</button>`;
}

function renderRemindersTable(data, meta) {
  const rows = (data.items || [])
    .map(
      (row) => `<tr>
        <td>${row.id}</td>
        <td>${escapeHtml(row.status)}</td>
        <td>${escapeHtml((row.at || "—").slice(0, 16))}</td>
        <td class="clip">${escapeHtml(row.title || "")}</td>
        <td>${escapeHtml(row.project || "—")}</td>
        <td>${row.remind_before ? `−${row.remind_before} мин` : "—"}</td>
        <td>${reminderActionButtons(row)}</td>
      </tr>`,
    )
    .join("");
  const filters = REMINDER_STATUS_FILTER.map(
    (f) =>
      `<option value="${escapeHtml(f.value)}"${f.value === remindersFilter ? " selected" : ""}>${escapeHtml(f.label)}</option>`,
  ).join("");
  return wrapDataTable(
    meta,
    `<div class="queue-toolbar">
      <label>Статус <select id="reminders-status-filter">${filters}</select></label>
    </div>`,
    `<table class="ui-table"><thead><tr>
      <th>#</th><th>статус</th><th>обновлено</th><th>сообщение</th><th>клиент</th><th>—</th><th></th>
    </tr></thead><tbody>${rows || `<tr><td colspan="7" class="muted">Пусто</td></tr>`}</tbody></table>`,
  );
}

function renderScheduleTable(allItems, meta) {
  const items = allItems.slice(meta.offset, meta.offset + meta.limit);
  const rows = items
    .map(
      (row) => `<tr>
        <td>${row.id}</td>
        <td>${escapeHtml(row.kind || "—")}</td>
        <td>${escapeHtml(row.schedule || "—")}</td>
        <td class="clip">${escapeHtml(row.text || "")}</td>
        <td><button type="button" class="btn-sm" data-cancel-job="${row.id}">cancel</button></td>
      </tr>`,
    )
    .join("");
  return wrapDataTable(
    meta,
    "",
    `<table class="ui-table"><thead><tr>
      <th>#</th><th>тип</th><th>режим</th><th>описание</th><th></th>
    </tr></thead><tbody>${rows || `<tr><td colspan="5" class="muted">Пусто</td></tr>`}</tbody></table>`,
  );
}

async function loadQueueDetail(tab, { resetPage = false } = {}) {
  queueTab = tab;
  if (resetPage && queuePage[tab]) {
    queuePage[tab].offset = 0;
  }
  const host = document.getElementById("queue-detail");
  if (!host) return;
  host.innerHTML = `<p class="muted">Загрузка…</p>`;
  document.querySelectorAll(".queue-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.queueTab === tab);
  });
  try {
    let html = "";
    const pg = queuePage[tab];
    if (tab === "vacancy") {
      const q = vacancyFilter ? `&status=${encodeURIComponent(vacancyFilter)}` : "";
      const sortQ = `&sort=${encodeURIComponent(vacancySort || "processed")}`;
      const data = await api(
        `/api/queues/vacancy?limit=${pg.limit}&offset=${pg.offset}${sortQ}${q}`,
      );
      queuePage.vacancy.offset = data.offset ?? pg.offset;
      html = renderVacancyTable(data, queuePageMeta(data, tab));
    } else if (tab === "apply") {
      const data = await api(
        `/api/queues/apply-attention?status=pending&limit=${pg.limit}&offset=${pg.offset}`,
      );
      queuePage.apply.offset = data.offset ?? pg.offset;
      html = renderApplyTable(data, queuePageMeta(data, tab));
    } else if (tab === "inbox") {
      const data = await api(
        `/api/queues/inbox?limit=${pg.limit}&offset=${pg.offset}`,
      );
      queuePage.inbox.offset = data.offset ?? pg.offset;
      html = renderInboxTable(data, queuePageMeta(data, tab));
    } else if (tab === "tasks") {
      const q = tasksFilter ? `&status=${encodeURIComponent(tasksFilter)}` : "";
      const data = await api(
        `/api/queues/tasks?limit=${pg.limit}&offset=${pg.offset}${q}`,
      );
      queuePage.tasks.offset = data.offset ?? pg.offset;
      html = renderTasksTable(data, queuePageMeta(data, tab));
    } else if (tab === "reminders") {
      const q = remindersFilter ? `&status=${encodeURIComponent(remindersFilter)}` : "";
      const data = await api(
        `/api/queues/reminders?limit=${pg.limit}&offset=${pg.offset}${q}`,
      );
      queuePage.reminders.offset = data.offset ?? pg.offset;
      html = renderRemindersTable(data, queuePageMeta(data, tab));
    } else if (tab === "schedule") {
      const data = await api("/api/queues/scheduled-jobs");
      const meta = {
        total: data.total ?? (data.items || []).length,
        limit: pg.limit,
        offset: pg.offset,
        tab,
      };
      if (meta.offset >= meta.total && meta.total > 0) {
        queuePage.schedule.offset = 0;
        meta.offset = 0;
      }
      html = renderScheduleTable(data.items || [], meta);
    }
    host.innerHTML = html;
    bindQueueActions();
  } catch (e) {
    host.innerHTML = `<p class="error">${escapeHtml(e.message)}</p>`;
  }
}

function bindQueueActions() {
  document.getElementById("vacancy-status-filter")?.addEventListener("change", (ev) => {
    vacancyFilter = ev.target.value;
    loadQueueDetail("vacancy", { resetPage: true });
  });
  document.getElementById("vacancy-sort-filter")?.addEventListener("change", (ev) => {
    vacancySort = ev.target.value;
    loadQueueDetail("vacancy", { resetPage: true });
  });
  document.getElementById("tasks-status-filter")?.addEventListener("change", (ev) => {
    tasksFilter = ev.target.value;
    loadQueueDetail("tasks", { resetPage: true });
  });
  document.getElementById("reminders-status-filter")?.addEventListener("change", (ev) => {
    remindersFilter = ev.target.value;
    loadQueueDetail("reminders", { resetPage: true });
  });
  document.querySelectorAll("[data-page-action]").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (btn.disabled) return;
      const t = btn.getAttribute("data-page-tab");
      const off = Number(btn.getAttribute("data-page-offset"));
      if (!t || !queuePage[t] || Number.isNaN(off)) return;
      queuePage[t].offset = Math.max(0, off);
      loadQueueDetail(t);
    });
  });
  document.querySelectorAll("[data-skip-vacancy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-skip-vacancy");
      if (!confirm(`Пропустить вакансию ${id}?`)) return;
      try {
        await api(`/api/queues/vacancy/${id}/status`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status: "skipped" }),
        });
        await refreshQueuesView();
      } catch (e) {
        alert(e.message);
      }
    });
  });
  document.querySelectorAll("[data-mark-inbox]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-mark-inbox");
      if (!confirm(`Отметить inbox #${id} обработанным?`)) return;
      try {
        await api(`/api/queues/inbox/${id}/mark-processed`, { method: "POST" });
        await refreshQueuesView();
      } catch (e) {
        alert(e.message);
      }
    });
  });
  document.querySelectorAll("[data-cancel-job]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-cancel-job");
      if (!confirm(`Отменить job #${id}?`)) return;
      try {
        await api(`/api/queues/scheduled-jobs/${id}/cancel`, { method: "POST" });
        await refreshQueuesView();
      } catch (e) {
        alert(e.message);
      }
    });
  });
  document.querySelectorAll("[data-task-status]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-task-status");
      const status = btn.getAttribute("data-task-status-value");
      if (!id || !status) return;
      try {
        await api(`/api/queues/tasks/${id}/status`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status }),
        });
        await refreshQueuesView();
      } catch (e) {
        alert(e.message);
      }
    });
  });
  document.querySelectorAll("[data-reminder-status]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-reminder-status");
      const status = btn.getAttribute("data-reminder-status-value");
      if (!id || !status) return;
      try {
        await api(`/api/queues/reminders/${id}/status`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ status }),
        });
        await refreshQueuesView();
      } catch (e) {
        alert(e.message);
      }
    });
  });
}

async function refreshQueuesView() {
  const data = await api("/api/queues/summary");
  setAgentBadge(data.agent_busy);
  const main = document.getElementById("main");
  main.innerHTML = renderQueues(data);
  document.querySelectorAll("[data-goto-view]").forEach((btn) => {
    btn.addEventListener("click", () => navigateTo(btn.getAttribute("data-goto-view")));
  });
  document.querySelectorAll(".queue-tab").forEach((b) => {
    b.addEventListener("click", () => loadQueueDetail(b.dataset.queueTab, { resetPage: true }));
  });
  await loadQueueDetail(queueTab);
}

const SYSTEMD_ONESHOT_UNITS = new Set();

function checkDotClass(ok) {
  if (ok === true) return "ok";
  if (ok === false) return "err";
  return "warn";
}

function systemdUnitVisual(unit, state) {
  const st = String(state ?? "").trim().toLowerCase();
  if (SYSTEMD_ONESHOT_UNITS.has(unit)) {
    if (st === "failed" || st === "error") {
      return {
        dot: "err",
        hint: "процесс не отвечает — смотрите логи ниже",
      };
    }
    return {
      dot: "ok",
      hint: "oneshot: постоянно active не нужен (inactive — норма); sync таймеров при старте сессии",
    };
  }
  if (st === "active") return { dot: "ok", hint: "" };
  if (st === "activating" || st === "reloading") return { dot: "warn", hint: "" };
  return { dot: "err", hint: "" };
}

function renderSystemdRows(systemd) {
  return Object.entries(systemd || {})
    .map(([u, st]) => {
      const vis = systemdUnitVisual(u, st);
      const hint = vis.hint
        ? `<div class="svc-hint">${escapeHtml(vis.hint)}</div>`
        : "";
      return `<tr>
        <td><span class="svc-unit-cell"><span class="svc-dot svc-dot--${vis.dot}" aria-hidden="true"></span><span>${escapeHtml(u)}</span></span>${hint}</td>
        <td>${escapeHtml(String(st))}</td>
        <td><button type="button" data-restart="${escapeHtml(u)}">restart</button></td>
      </tr>`;
    })
    .join("");
}

function statusSummaryHtml(status) {
  const hookOk = status.hook?.ok === true;
  const vmOk = status.vacancy_monitor_mcp?.ok === true;
  return `<p id="status-summary" class="status-summary">PID воркера: ${status.harness_pid ?? "—"} ·
    <span class="status-check"><span class="svc-dot svc-dot--${checkDotClass(hookOk)}" aria-hidden="true"></span>API: ${hookOk ? "OK" : "FAIL"}</span> ·
    <span class="status-check"><span class="svc-dot svc-dot--${checkDotClass(vmOk)}" aria-hidden="true"></span>харнес-воркер: ${vmOk ? "OK" : "FAIL"}</span></p>`;
}

function formatStatusLogText(logs) {
  return (logs?.lines || []).join("\n") || logs?.error || "нет строк";
}

function renderStatus(status, logs) {
  const logText = formatStatusLogText(logs);
  return `
    <div class="status-layout">
    <div class="panel status-panel-top">
    ${statusSummaryHtml(status)}
    <h3>Процессы демо</h3>
    <div class="table-shell"><table class="ui-table"><thead><tr><th>Unit</th><th>State</th><th></th></tr></thead><tbody id="status-systemd-tbody">${renderSystemdRows(status.systemd)}</tbody></table></div>
    </div>
    <div class="panel status-panel-logs"><h2>Логи харнес-воркера</h2>
    <div id="status-logs-scroll" class="status-logs-scroll">
    <pre id="status-logs-pre" class="log">${escapeHtml(logText)}</pre></div></div>
    </div>`;
}

let statusPollTimer = null;
let statusStickToBottom = true;
let statusScrollBound = false;
const STATUS_SCROLL_PIN_PX = 48;

function stopStatusPoll() {
  if (statusPollTimer != null) {
    clearTimeout(statusPollTimer);
    statusPollTimer = null;
  }
}

function statusLogsScrollEl() {
  return document.getElementById("status-logs-scroll");
}

function statusLogsPreEl() {
  return document.getElementById("status-logs-pre");
}

function isStatusLogsPinnedToBottom() {
  const sc = statusLogsScrollEl();
  if (!sc) return true;
  return sc.scrollHeight - sc.scrollTop - sc.clientHeight <= STATUS_SCROLL_PIN_PX;
}

function bindStatusScrollStickOnce() {
  if (statusScrollBound) return;
  const sc = statusLogsScrollEl();
  if (!sc) return;
  statusScrollBound = true;
  sc.addEventListener(
    "scroll",
    () => {
      statusStickToBottom = isStatusLogsPinnedToBottom();
    },
    { passive: true },
  );
}

function scrollStatusLogsToBottom({ stick = true } = {}) {
  const sc = statusLogsScrollEl();
  if (!sc) return;
  sc.scrollTop = Math.max(0, sc.scrollHeight - sc.clientHeight);
  if (stick) statusStickToBottom = true;
}

function captureStatusLogScrollAnchor() {
  const sc = statusLogsScrollEl();
  const pre = statusLogsPreEl();
  if (!sc || !pre) return { mode: "bottom" };
  if (statusStickToBottom || isStatusLogsPinnedToBottom()) {
    return { mode: "bottom" };
  }
  const text = pre.textContent || "";
  const lines = text.split("\n");
  const distFromBottom = sc.scrollHeight - sc.scrollTop - sc.clientHeight;
  if (!lines.length) return { mode: "bottom", distFromBottom };
  const style = getComputedStyle(pre);
  const lineHeight = parseFloat(style.lineHeight) || 16;
  const padTop = parseFloat(style.paddingTop) || 0;
  const lineIndex = Math.min(
    lines.length - 1,
    Math.max(0, Math.floor((sc.scrollTop - padTop) / lineHeight)),
  );
  return {
    mode: "line",
    lineText: lines[lineIndex],
    lineIndex,
    offsetInLine: sc.scrollTop - padTop - lineIndex * lineHeight,
    distFromBottom,
  };
}

function restoreStatusLogScrollAnchor(anchor, newText) {
  const sc = statusLogsScrollEl();
  const pre = statusLogsPreEl();
  if (!sc || !pre) return;
  if (anchor.mode === "bottom" || statusStickToBottom) {
    scrollStatusLogsToBottom({ stick: false });
    return;
  }
  const lines = newText.split("\n");
  let idx = -1;
  if (anchor.lineText) {
    const start = Math.max(0, (anchor.lineIndex ?? 0) - 8);
    for (let i = start; i < lines.length; i += 1) {
      if (lines[i] === anchor.lineText) {
        idx = i;
        break;
      }
    }
    if (idx < 0) idx = lines.indexOf(anchor.lineText);
  }
  if (idx >= 0) {
    const style = getComputedStyle(pre);
    const lineHeight = parseFloat(style.lineHeight) || 16;
    const padTop = parseFloat(style.paddingTop) || 0;
    sc.scrollTop = Math.max(0, padTop + idx * lineHeight + (anchor.offsetInLine || 0));
    statusStickToBottom = isStatusLogsPinnedToBottom();
    return;
  }
  if (anchor.distFromBottom != null) {
    sc.scrollTop = Math.max(0, sc.scrollHeight - sc.clientHeight - anchor.distFromBottom);
    statusStickToBottom = isStatusLogsPinnedToBottom();
  }
}

function applyStatusLogsText(text) {
  const pre = statusLogsPreEl();
  if (!pre) return;
  const anchor = captureStatusLogScrollAnchor();
  pre.textContent = text;
  requestAnimationFrame(() => restoreStatusLogScrollAnchor(anchor, text));
}

function patchStatusDom(status, logs) {
  const summary = document.getElementById("status-summary");
  if (summary) summary.outerHTML = statusSummaryHtml(status);
  const tbody = document.getElementById("status-systemd-tbody");
  if (tbody) tbody.innerHTML = renderSystemdRows(status.systemd);
  applyStatusLogsText(formatStatusLogText(logs));
}

async function refreshStatusData() {
  const [status, logs] = await Promise.all([
    api("/api/status"),
    api("/api/logs/harness?tail=120"),
  ]);
  setAgentBadge(status.agent_busy);
  if (document.getElementById("status-logs-pre")) {
    patchStatusDom(status, logs);
  }
  return { status, logs };
}

function startStatusPoll() {
  stopStatusPoll();
  const tick = () => {
    if (document.hidden || currentView !== "status") return;
    refreshStatusData().catch(() => {});
    statusPollTimer = setTimeout(tick, 3000);
  };
  if (document.hidden) return;
  statusPollTimer = setTimeout(tick, 3000);
}

async function loadStatusView() {
  stopChatPoll();
  statusScrollBound = false;
  statusStickToBottom = true;
  const { status, logs } = await refreshStatusData();
  const main = document.getElementById("main");
  main.innerHTML = renderStatus(status, logs);
  bindStatusScrollStickOnce();
  bindStatusActions();
  requestAnimationFrame(() => scrollStatusLogsToBottom());
  startStatusPoll();
}

let chatPollTimer = null;
let chatLastId = 0;
/** Граница «Новые сообщения»: id первого непрочитанного, зафиксированная при открытии чата. */
let chatFirstUnreadId = null;
/** Сколько новых сообщений ниже окна (для бейджа кнопки «вниз»). */
let chatPendingNewCount = 0;
/** Максимальный id, уже учтённый в счётчике новых (чтобы не считать догрузку дважды). */
let chatKnownMaxId = 0;
let chatPrefsModalBound = false;
/** @type {ChatThread | null} */
let chatThread = null;
/** @type {ChatVoiceController | null} */
let chatVoiceController = null;
/** Пользователь у низа — продолжаем следовать при росте контента (стриминг). */
let chatStickToBottom = true;
let chatScrollObserver = null;
let chatScrollFollowRaf = null;
let chatScrollBound = false;
let chatLastScrollTop = 0;
/** Пользователь сам крутил ленту после открытия — не переякориваем на непрочитанное. */
let chatUserScrolledSinceLoad = false;
/** Поколение загрузки чата: отменяет отложенные переякорения при переключении канала. */
let chatLoadSeq = 0;
/** Ответ на сообщение: {id, label, text} или null. В текст поля ввода не вклеивается. */
let chatReplyTo = null;

/** @type {Map<number, { key: string, html: string }>} */
const chatRowHtmlCache = new Map();

function messageRowCacheKey(m) {
  const v = m.voice;
  const unreadMark = chatFirstUnreadId != null && m.id === chatFirstUnreadId ? 1 : 0;
  return `${m.direction}|${m.text ?? ""}|${v?.available ? 1 : 0}|${v?.legacy ? 1 : 0}|u${unreadMark}|r${m.reply_to_id ?? ""}:${m.reply_to?.text ?? ""}`;
}

function renderChatMessageRowCached(m) {
  const key = messageRowCacheKey(m);
  const hit = chatRowHtmlCache.get(m.id);
  if (hit?.key === key) return hit.html;
  const html = renderChatMessageRow(m);
  chatRowHtmlCache.set(m.id, { key, html });
  return html;
}

function clearChatRowHtmlCache() {
  chatRowHtmlCache.clear();
}

/** Включить follow только у самого низа; выключить — при любом скролле вверх. */
const CHAT_SCROLL_STICK_PX = 4;

function chatPrefsModalEl() {
  return document.getElementById("chat-prefs-modal");
}

function bindChatPrefsModalOnce() {
  if (chatPrefsModalBound) return;
  chatPrefsModalBound = true;
  const modal = chatPrefsModalEl();
  modal?.querySelectorAll("[data-modal-close]").forEach((el) => {
    el.addEventListener("click", closeChatPrefsModal);
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !chatPrefsModalEl()?.classList.contains("hidden")) {
      closeChatPrefsModal();
    }
  });
}

function openChatPrefsModal() {
  bindChatPrefsModalOnce();
  const modal = chatPrefsModalEl();
  const mount = document.getElementById("chat-prefs-mount");
  if (!modal || !mount) return;
  mount.innerHTML = renderDisplayPrefsPanel({ idPrefix: "chat-pref" });
  wireDisplayPrefs("chat-pref");
  modal.classList.remove("hidden");
  modal.setAttribute("aria-hidden", "false");
  document.body.classList.add("ui-modal-open");
}

function closeChatPrefsModal() {
  const modal = chatPrefsModalEl();
  if (!modal) return;
  modal.classList.add("hidden");
  modal.setAttribute("aria-hidden", "true");
  document.body.classList.remove("ui-modal-open");
}

function startChatPoll() {
  if (chatPollTimer != null) {
    clearTimeout(chatPollTimer);
    chatPollTimer = null;
  }
  const tick = () => {
    if (document.hidden || currentView !== "chat") return;
    refreshChatLog().catch(() => {});
    const busy = document.getElementById("agent-badge")?.dataset?.busy === "1";
    chatPollTimer = setTimeout(tick, busy ? 450 : 2000);
  };
  if (document.hidden) return;
  chatPollTimer = setTimeout(tick, 450);
}

function stopChatPoll() {
  if (chatPollTimer != null) {
    clearTimeout(chatPollTimer);
    chatPollTimer = null;
  }
  stopChatScrollFollow();
}

function stopChatScrollFollow() {
  chatScrollObserver?.disconnect();
  chatScrollObserver = null;
  if (chatScrollFollowRaf) {
    cancelAnimationFrame(chatScrollFollowRaf);
    chatScrollFollowRaf = null;
  }
}

function bindChatScrollStickOnce() {
  if (chatScrollBound) return;
  const sc = chatScrollEl();
  if (!sc) return;
  chatScrollBound = true;
  chatLastScrollTop = sc.scrollTop;
  for (const evName of ["wheel", "touchstart", "pointerdown", "keydown"]) {
    sc.addEventListener(
      evName,
      () => {
        chatUserScrolledSinceLoad = true;
      },
      { passive: true },
    );
  }
  sc.addEventListener(
    "scroll",
    () => {
      const top = sc.scrollTop;
      if (top < chatLastScrollTop - 0.01) {
        chatStickToBottom = false;
      } else if (sc.scrollHeight - top - sc.clientHeight <= CHAT_SCROLL_STICK_PX) {
        chatStickToBottom = true;
      }
      const distBottom = sc.scrollHeight - top - sc.clientHeight;
      if (top !== chatLastScrollTop) {
        chatScrollLog("app-scroll-stick", {
          top,
          prevTop: chatLastScrollTop,
          deltaTop: top - chatLastScrollTop,
          distBottom,
          chatStickToBottom,
        });
      }
      chatLastScrollTop = top;
      chatThread?.setFollowBottom(chatStickToBottom);
      if (chatStickToBottom) chatPendingNewCount = 0;
      updateChatJumpButton();
    },
    { passive: true },
  );
}

function startChatScrollFollow() {
  stopChatScrollFollow();
  bindChatScrollStickOnce();
  const log = document.getElementById("chat-log");
  if (!log || typeof ResizeObserver === "undefined") return;
  chatScrollObserver = new ResizeObserver((entries) => {
    chatScrollLog("resize-chat-log", {
      entries: entries.map((e) => ({ w: e.contentRect.width, h: e.contentRect.height })),
      chatStickToBottom,
    });
    scheduleChatScrollFollow();
  });
  chatScrollObserver.observe(log);
}

function scheduleChatScrollFollow() {
  if (!chatStickToBottom) return;
  const sc = chatScrollEl();
  if (sc && sc.scrollHeight - sc.scrollTop - sc.clientHeight <= CHAT_SCROLL_STICK_PX) return;
  if (chatScrollFollowRaf) return;
  chatScrollLog("scheduleChatScrollFollow", { chatStickToBottom });
  chatScrollFollowRaf = requestAnimationFrame(() => {
    chatScrollFollowRaf = null;
    if (!chatStickToBottom) return;
    chatScrollLog("chatScrollFollow-rAF", {});
    scrollChatToBottom({ stick: false, smooth: false });
  });
}

function chatEmptyHtml() {
  const slug = escapeHtml(currentChatSlug);
  return `<div class="chat-empty"><p>Начните диалог — ответ агента появится здесь.</p><p class="muted">Сообщение уйдёт харнес-воркеру (opencode run); ответ придёт сюда же.</p></div>`;
}

function ensureChatThread() {
  const log = document.getElementById("chat-log");
  const sc = chatScrollEl();
  if (!log || !sc) return null;
  if (chatThread && chatThread.logEl === log) return chatThread;
  chatThread = new ChatThread({
    logEl: log,
    scrollEl: sc,
    renderRow: renderChatMessageRowCached,
    emptyHtml: chatEmptyHtml(),
    onNeedOlder: () => {
      loadOlderChatMessages().catch(() => {});
    },
    onRowsEvicted: (ids) => chatVoiceController?.evictTracks(ids),
  });
  chatThread.setFollowBottom(chatStickToBottom);
  return chatThread;
}

async function loadOlderChatMessages() {
  const thread = chatThread;
  if (!thread || thread.loadingBefore || !thread.hasMoreBefore) return;
  const oldest = thread.oldestId();
  if (!oldest) return;
  thread.loadingBefore = true;
  try {
    const data = await api(
      `/api/chat/messages?${chatChannelQuery(`before_id=${oldest}&limit=${CHAT_PAGE_LIMIT}`)}`,
    );
    thread.preserveScrollOnPrepend(() => {
      thread.ingest(data.items || [], {
        prepend: true,
        hasMoreBefore: data.has_more_before ?? false,
      });
    });
  } finally {
    thread.loadingBefore = false;
  }
}

/** Окно сообщений вокруг anchorId: контекст сверху + сами новые сообщения снизу. */
async function fetchChatAround(anchorId, { beforeLimit = CHAT_INITIAL_LIMIT, afterLimit = 200 } = {}) {
  const [before, after] = await Promise.all([
    api(`/api/chat/messages?${chatChannelQuery(`before_id=${anchorId}&limit=${beforeLimit}`)}`),
    api(`/api/chat/messages?${chatChannelQuery(`after_id=${anchorId - 1}&limit=${afterLimit}`)}`),
  ]);
  const merged = new Map();
  for (const m of [...(before.items || []), ...(after.items || [])]) merged.set(m.id, m);
  return {
    items: [...merged.values()].sort((a, b) => a.id - b.id),
    has_more_before: before.has_more_before,
    agent_busy: after.agent_busy,
    agent_progress: after.agent_progress || "",
    agents: after.agents || [],
  };
}

async function fetchFirstUnreadId(readCursor) {
  const data = await api(
    `/api/chat/messages?${chatChannelQuery(`after_id=${readCursor}&limit=1`)}`,
  );
  return data.items?.[0]?.id ?? null;
}

function persistChatScrollIfActive() {
  if (currentView !== "chat" || !chatThread) return;
  saveChatScrollState(
    chatThread.captureScrollState(isChatPinnedToBottom() || chatStickToBottom),
    chatScrollStorageKey(),
  );
}

function typingRowHtml(progressText) {
  return `<div class="chat-row chat-row--assistant chat-row--typing" id="chat-typing" aria-live="polite">
          <div class="chat-row-inner">
            <div class="chat-avatar" aria-hidden="true"><span>A</span></div>
            <div class="chat-bubble chat-bubble--progress">${progressBubbleHtml(progressText)}</div>
          </div>
        </div>`;
}

/** Одна строка для цитаты: схлопнуть пробелы/переносы, обрезать. */
function chatReplySnippet(text) {
  return (text || "").replace(/\s+/g, " ").trim().slice(0, 120);
}

function scrollChatToMessage(id) {
  const row = document.querySelector(
    `article.chat-row[data-message-id="${Number(id)}"]`,
  );
  if (!row) return;
  row.scrollIntoView({ behavior: "smooth", block: "center" });
  row.classList.remove("chat-row--reply-flash");
  void row.offsetWidth;
  row.classList.add("chat-row--reply-flash");
}

/** Плашка «отвечаем на …» над полем ввода (как в Telegram); replace, не append. */
function renderChatReplyPreview() {
  const el = document.getElementById("chat-reply-preview");
  if (!el) return;
  if (!chatReplyTo) {
    el.classList.add("hidden");
    el.innerHTML = "";
    return;
  }
  el.classList.remove("hidden");
  el.innerHTML = `
    <button type="button" class="chat-reply-preview-main" title="Перейти к сообщению">
      <span class="chat-reply-preview-texts">
        <strong>${escapeHtml(chatReplyTo.label)}</strong>
        <span class="chat-reply-preview-snippet">${escapeHtml(chatReplyTo.text)}</span>
      </span>
    </button>
    <button type="button" class="chat-reply-preview-close" aria-label="Отменить ответ на сообщение" title="Отменить">×</button>`;
  el.querySelector(".chat-reply-preview-main")?.addEventListener("click", () => {
    if (chatReplyTo) scrollChatToMessage(chatReplyTo.id);
  });
  el.querySelector(".chat-reply-preview-close")?.addEventListener("click", () => {
    setChatReplyTo(null);
    document.getElementById("chat-input")?.focus();
  });
}

function setChatReplyTo(reply) {
  chatReplyTo = reply
    ? {
        id: Number(reply.id),
        label: (reply.label || "").trim() || "Сообщение",
        text: chatReplySnippet(reply.text || ""),
      }
    : null;
  if (chatReplyTo && (!chatReplyTo.id || !chatReplyTo.text)) chatReplyTo = null;
  renderChatReplyPreview();
}

function setupChatContextMenu() {
  const log = document.getElementById("chat-log");
  if (!log || log.dataset.ctxBound === "1") return;
  log.dataset.ctxBound = "1";
  let menu = document.getElementById("chat-context-menu");
  const menuFresh = !menu;
  if (!menu) {
    menu = document.createElement("div");
    menu.id = "chat-context-menu";
    menu.className = "chat-context-menu hidden";
    menu.innerHTML = `
      <button type="button" data-action="reply">Ответить</button>
      <button type="button" data-action="copy">Копировать</button>
    `;
    document.body.appendChild(menu);
  }
  const hide = () => menu.classList.add("hidden");
  // Слушатели на вечных menu/document — только при создании меню: #chat-log
  // пересоздаётся при каждой загрузке чата, иначе клик срабатывал N раз.
  if (menuFresh) {
    document.addEventListener("click", hide);
    document.addEventListener("contextmenu", (ev) => {
      if (!ev.target.closest("#chat-log")) hide();
    });
    menu.addEventListener("click", (ev) => {
      const btn = ev.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.getAttribute("data-action");
      if (action === "reply") {
        setChatReplyTo({
          id: menu.dataset.messageId,
          label: menu.dataset.label || "",
          text: menu.dataset.text || "",
        });
        document.getElementById("chat-input")?.focus();
      } else if (action === "copy") {
        const text = menu.dataset.text || "";
        if (navigator.clipboard) navigator.clipboard.writeText(text).catch(() => {});
      }
      hide();
    });
  }
  log.addEventListener("contextmenu", (ev) => {
    const row = ev.target.closest("article.chat-row");
    if (!row) return;
    ev.preventDefault();
    const id = row.getAttribute("data-message-id");
    menu.dataset.messageId = id || "";
    // Только тело сообщения, без шапки пузыря (.chat-bubble включал label+время).
    const text =
      row.querySelector(".md-content")?.textContent ||
      row.querySelector(".chat-bubble")?.textContent ||
      "";
    menu.dataset.text = text.trim();
    const label = row.querySelector(".chat-label")?.textContent || "";
    menu.dataset.label = label.trim();
    menu.style.left = `${ev.clientX}px`;
    menu.style.top = `${ev.clientY}px`;
    menu.classList.remove("hidden");
  });
  log.addEventListener("click", (ev) => {
    const quote = ev.target.closest(".chat-quote[data-reply-target]");
    if (!quote) return;
    scrollChatToMessage(quote.getAttribute("data-reply-target"));
  });
}

function renderChatMessageRow(m) {
  const isUser = m.direction === "in";
  const rowClass = isUser ? "chat-row chat-row--user" : "chat-row chat-row--assistant";
  const firstUnread = chatFirstUnreadId != null && m.id === chatFirstUnreadId;
  const unreadClass = firstUnread ? " chat-row--first-unread" : "";
  const divider = firstUnread
    ? `<div class="chat-new-divider" role="separator" aria-label="Новые сообщения"><span>Новые сообщения</span></div>`
    : "";
  const label = isUser ? "Вы" : "AI-агент";
  const time = m.created_at
    ? `<time class="chat-time" datetime="">${escapeHtml(m.created_at)}</time>`
    : "";
  const avatar = isUser
    ? ""
    : '<div class="chat-avatar" aria-hidden="true"><span>AI</span></div>';
  const reply = m.reply_to;
  const quoteHtml = reply
    ? `<button type="button" class="chat-quote" data-reply-target="${Number(reply.id)}" title="Перейти к сообщению">
         <span class="chat-quote-label">${escapeHtml(reply.direction === "in" ? "Вы" : "AI-агент")}</span>
         <span class="chat-quote-text">${escapeHtml(chatReplySnippet(reply.text || ""))}</span>
       </button>`
    : "";
  const body = isVoiceMessage(m)
    ? voiceMessageBodyHtml(m, { escapeHtml, renderMarkdown })
    : `<div class="md-content">${renderMarkdown(m.text)}</div>`;
  return `
    <article class="${rowClass}${unreadClass}" data-message-id="${m.id}">
      ${divider}
      <div class="chat-row-inner">
        ${avatar}
        <div class="chat-bubble">
          <header class="chat-meta"><span class="chat-label">${label}</span>${time}</header>
          ${quoteHtml}
          ${body}
        </div>
      </div>
    </article>`;
}

function chatScrollEl() {
  return document.getElementById("chat-scroll");
}

function scrollChatToBottom({ stick = true, smooth = true, instant = false } = {}) {
  chatScrollLog("scrollChatToBottom", { stick, smooth, instant, chatStickToBottom });
  const thread = chatThread;
  if (thread) {
    thread.scrollToBottom({ instant, smooth: smooth && !instant });
    if (stick) chatStickToBottom = true;
    return;
  }
  const sc = chatScrollEl();
  if (!sc) return;
  const top = Math.max(0, sc.scrollHeight - sc.clientHeight);
  if (smooth && typeof sc.scrollTo === "function") {
    sc.scrollTo({ top, behavior: "smooth" });
  } else {
    sc.scrollTop = top;
  }
  if (stick) chatStickToBottom = true;
}

function isChatPinnedToBottom() {
  const sc = chatScrollEl();
  if (!sc) return true;
  return sc.scrollHeight - sc.scrollTop - sc.clientHeight <= CHAT_SCROLL_STICK_PX;
}

/** Плавающая кнопка «вниз» с бейджем новых сообщений (как в Telegram). */
function updateChatJumpButton() {
  const btn = document.getElementById("chat-jump-bottom");
  if (!btn) return;
  const show = !isChatPinnedToBottom();
  btn.classList.toggle("hidden", !show);
  const badge = document.getElementById("chat-jump-bottom-badge");
  if (badge) {
    const label = formatUnreadCount(chatPendingNewCount);
    badge.textContent = label;
    badge.classList.toggle("hidden", !label);
  }
  btn.setAttribute(
    "aria-label",
    chatPendingNewCount > 0
      ? `Спуститься вниз, новых сообщений: ${chatPendingNewCount}`
      : "Спуститься вниз",
  );
}

/** Одна строка-ссылка в чате: факт наличия агентов этого подраздела (+ таймер). */
function renderChatAgentsStrip(matching) {
  const strip = document.getElementById("chat-agents-strip");
  if (!strip) return;
  if (!matching.length) {
    strip.classList.add("hidden");
    strip.innerHTML = "";
    return;
  }
  const one = matching.length === 1;
  const label = one ? "Работает агент" : `Работают агенты (${matching.length})`;
  const parts = matching
    .map((a) => {
      const who = [a.worker_key, a.kind_label].filter(Boolean).join(" · ");
      return `${escapeHtml(who || "агент")} ${elapsedHtml(a.started_at, a.elapsed_s)}`;
    })
    .join(" &nbsp;·&nbsp; ");
  strip.innerHTML = `<span aria-hidden="true">⏳</span> <strong>${label}:</strong> ${parts} <span class="chat-agents-strip-link">подробности →</span>`;
  strip.classList.remove("hidden");
}

function syncChatBusyUi(agentBusy, agentProgress = "", agents = null) {
  const allAgents = agents ?? parseAgentsFromProgress(agentProgress);
  setAgentBadge(agentBusy, allAgents.length);
  const stopBtn = document.getElementById("btn-chat-stop");
  if (stopBtn) stopBtn.disabled = !agentBusy;
  // Большой пузырь прогресса в чат больше не рисуем: чужие/все агенты кашей
  // путались. В подразделе — только одна строка про его агентов, клик ведёт
  // в раздел «Агенты» с развёрнутыми логами.
  document.getElementById("chat-typing")?.remove();
  renderChatAgentsStrip(allAgents.filter((a) => agentMatchesChannel(a, currentChatSlug)));
}

/* ---- Раздел «Агенты»: все активные воркеры с развёрнутым прогрессом ---- */

let agentsPollTimer = null;
let agentsFingerprint = "";

function agentCardHtml(agent) {
  const title = [agent.worker_key, agent.kind_label].filter(Boolean).join(" · ") || "агент";
  const channel = agent.channel_slug
    ? `<span class="muted">раздел: ${escapeHtml(chatMetaForSlug(agent.channel_slug).title)}</span>`
    : `<span class="muted">раздел: общий список</span>`;
  const model = agent.model ? `<span class="muted">${escapeHtml(agent.model)}</span>` : "";
  return `<article class="agent-card">
    <header class="agent-card-head">
      <strong>${escapeHtml(title)}</strong>
      ${elapsedHtml(agent.started_at, agent.elapsed_s)}
      ${channel}${model}
    </header>
    <div class="chat-bubble chat-bubble--progress agent-progress">${progressBubbleHtml(agent.progress || "")}</div>
  </article>`;
}

function renderAgents(agents) {
  if (!agents.length) {
    return `<div class="panel"><h2>Активные агенты</h2><p class="muted">Сейчас никто не работает. Ходы появятся здесь с таймером и логом.</p></div>`;
  }
  return `<div class="agents-list"><h2 class="agents-title">Активные агенты (${agents.length})</h2>
    ${agents.map(agentCardHtml).join("")}</div>`;
}

function stopAgentsPoll() {
  if (agentsPollTimer != null) {
    clearTimeout(agentsPollTimer);
    agentsPollTimer = null;
  }
}

function startAgentsPoll() {
  stopAgentsPoll();
  const tick = () => {
    if (document.hidden || currentView !== "agents") return;
    refreshAgentsView({ quiet: true }).catch(() => {});
    agentsPollTimer = setTimeout(tick, 1500);
  };
  if (document.hidden) return;
  agentsPollTimer = setTimeout(tick, 1500);
}

async function refreshAgentsView({ quiet = false } = {}) {
  const data = await api("/api/agents");
  const agents = normalizeAgents(data);
  setAgentBadge(data.agent_busy, agents.length);
  const fingerprint = agents.map((a) => `${a.worker_key}|${a.progress || ""}`).join("\n---\n");
  const main = document.getElementById("main");
  if (!quiet || fingerprint !== agentsFingerprint) {
    const scrollTop = main?.scrollTop || 0;
    if (main) main.innerHTML = renderAgents(agents);
    if (main) main.scrollTop = scrollTop;
    agentsFingerprint = fingerprint;
  }
  return data;
}

async function loadAgentsView() {
  stopChatPoll();
  agentsFingerprint = "";
  await refreshAgentsView();
  startAgentsPoll();
}

function renderDisplayPrefsPanel({ collapsible = false, idPrefix = "pref" } = {}) {
  const prefs = loadDisplayPrefs();
  const fields = renderDisplayPrefsFields(prefs, idPrefix);
  const inner = `
    <form class="display-prefs-form" data-prefs-root="${escapeHtml(idPrefix)}">
      ${fields}
      <div class="actions display-prefs-actions">
        <button type="button" class="btn-secondary" data-prefs-reset="${escapeHtml(idPrefix)}">Сброс</button>
        <button type="button" data-prefs-save="${escapeHtml(idPrefix)}">Сохранить</button>
      </div>
    </form>`;
  if (collapsible) {
    return `<details class="chat-appearance"><summary>Оформление чата</summary>${inner}</details>`;
  }
  return `<div class="panel panel--display"><h3>Оформление интерфейса</h3><p class="muted">Тема, чат и таблицы — сохраняется в этом браузере (localStorage).</p>${inner}</div>`;
}

function wireDisplayPrefs(idPrefix) {
  const form = document.querySelector(`form[data-prefs-root="${idPrefix}"]`);
  if (!form) return;
  bindDisplayPrefsForm(form, (prefs) => saveDisplayPrefs(prefs));
  form.querySelector(`[data-prefs-save="${idPrefix}"]`)?.addEventListener("click", () => {
    saveDisplayPrefs(readDisplayPrefsFromForm(form));
  });
  form.querySelector(`[data-prefs-reset="${idPrefix}"]`)?.addEventListener("click", () => {
    saveDisplayPrefs({ ...DISPLAY_PREF_DEFAULTS });
    form.querySelectorAll("[data-pref-key]").forEach((el) => {
      const key = el.getAttribute("data-pref-key");
      if (key && key in DISPLAY_PREF_DEFAULTS) {
        el.value = String(DISPLAY_PREF_DEFAULTS[key]);
      }
    });
    applyDisplayPrefs(loadDisplayPrefs());
    form.querySelectorAll("[data-pref-out]").forEach((out) => {
      const key = out.getAttribute("data-pref-out");
      const input = form.querySelector(`[data-pref-key="${key}"]`);
      if (!input) return;
      const unit =
        key === "chatLineHeight"
          ? ""
          : key === "chatThreadMax"
            ? " rem"
            : " px";
      out.textContent = `${input.value}${unit}`;
    });
  });
}

function chatChannelButtonInner(c, activeSlug) {
  const active = c.slug === activeSlug ? " active" : "";
  return `<button type="button" class="nav-tree-btn chat-channel-btn${active}"
        data-chat-channel="${escapeHtml(c.slug)}"
        title="${escapeHtml(c.desc)}">
        <span class="nav-tree-btn-label">${escapeHtml(c.title)}</span>
        <span class="chat-unread-badge hidden" data-unread-for="${escapeHtml(c.slug)}" aria-hidden="true"></span>
      </button>`;
}

function chatTreeButtonsHtml(activeSlug) {
  return CHAT_CHANNELS.map((c) => chatChannelButtonInner(c, activeSlug)).join("");
}

function markActiveChatRead() {
  if (currentView === "chat" && chatLastId > 0) {
    markChatReadCursor(currentChatSlug, chatLastId);
  }
}

/** Счётчики непрочитанного + первичная инициализация курсоров (первый визит = всё прочитано). */
async function fetchChatUnreadSnapshot() {
  let cursors = loadChatReadCursors();
  let data = await api(`/api/chat/unread?read=${encodeURIComponent(JSON.stringify(cursors))}`);
  if (applyReadBaseline(data.max_ids, CHAT_SLUG_LIST)) {
    cursors = loadChatReadCursors();
    data = await api(`/api/chat/unread?read=${encodeURIComponent(JSON.stringify(cursors))}`);
  }
  return data;
}

async function refreshChatUnread() {
  if (!token() || document.hidden) return;
  try {
    markActiveChatRead();
    const data = await fetchChatUnreadSnapshot();
    applyChatUnreadBadges(data.channels || {}, Number(data.total) || 0);
  } catch {
    /* ignore poll errors */
  }
}

function startChatUnreadPoll() {
  if (chatUnreadPollTimer != null) {
    clearTimeout(chatUnreadPollTimer);
    chatUnreadPollTimer = null;
  }
  const tick = () => {
    if (document.hidden || !token()) return;
    refreshChatUnread().finally(() => {
      if (document.hidden || !token()) return;
      const onChat = currentView === "chat";
      const busy = document.getElementById("agent-badge")?.dataset?.busy === "1";
      const delay = onChat && busy ? 600 : onChat ? 2200 : 4500;
      chatUnreadPollTimer = setTimeout(tick, delay);
    });
  };
  if (document.hidden || !token()) return;
  refreshChatUnread().finally(() => {
    chatUnreadPollTimer = setTimeout(tick, 800);
  });
}

function stopChatUnreadPoll() {
  if (chatUnreadPollTimer != null) {
    clearTimeout(chatUnreadPollTimer);
    chatUnreadPollTimer = null;
  }
}

/** Горизонтальная полоса — только узкие экраны (дерево в sidebar скрыто). */
function renderChatSubnavMobile(activeSlug) {
  return `<nav class="chat-channels chat-channels--mobile" aria-label="Темы чата">
    ${chatTreeButtonsHtml(activeSlug)}
  </nav>`;
}

let sidebarChatTreeBound = false;

function ensureSidebarChatTree() {
  ensureChatNavUnreadBadge();
  const chatBtn = document.querySelector('.nav-btn[data-view="chat"]');
  if (!chatBtn) return;
  let group = document.getElementById("nav-chat-group");
  if (!group) {
    group = document.createElement("div");
    group.id = "nav-chat-group";
    group.className = "nav-group";
    chatBtn.parentNode.insertBefore(group, chatBtn);
    group.appendChild(chatBtn);
    const tree = document.createElement("div");
    tree.id = "nav-chat-tree";
    tree.className = "nav-tree";
    tree.setAttribute("role", "group");
    tree.setAttribute("aria-label", "Темы чата");
    group.appendChild(tree);
  }
  const tree = document.getElementById("nav-chat-tree");
  if (tree && (!tree.children.length || !tree.querySelector("[data-unread-for]"))) {
    tree.innerHTML = chatTreeButtonsHtml(currentChatSlug);
  }
  bindSidebarChatTreeOnce();
}

function bindSidebarChatTreeOnce() {
  if (sidebarChatTreeBound) return;
  sidebarChatTreeBound = true;
  document.getElementById("nav-chat-tree")?.addEventListener("click", (ev) => {
    const btn = ev.target.closest("[data-chat-channel]");
    if (!btn) return;
    const slug = btn.getAttribute("data-chat-channel");
    if (!slug || !CHAT_SLUGS.has(slug)) return;
    if (slug === currentChatSlug && currentView === "chat") return;
    navigateToChat(slug).catch((e) => alert(e.message));
  });
}

function syncSidebarChatTree(view, slug = currentChatSlug) {
  ensureSidebarChatTree();
  const chatBtn = document.querySelector('.nav-btn[data-view="chat"]');
  const onChat = view === "chat";
  chatBtn?.classList.toggle("nav-btn--section", onChat);
  chatBtn?.classList.toggle("active", onChat);
  document.querySelectorAll("#nav-chat-tree [data-chat-channel]").forEach((btn) => {
    btn.classList.toggle("active", onChat && btn.getAttribute("data-chat-channel") === slug);
  });
  document.querySelectorAll(".chat-channels--mobile [data-chat-channel]").forEach((btn) => {
    btn.classList.toggle("active", onChat && btn.getAttribute("data-chat-channel") === slug);
  });
}

function renderChat() {
  return `
    ${renderChatSubnavMobile(currentChatSlug)}
    <section class="chat-view" aria-label="Чат с ассистентом">
      <button type="button" id="chat-agents-strip" class="chat-agents-strip hidden" title="Открыть всех активных агентов"></button>
      <div class="chat-body">
        <div class="chat-scroll" id="chat-scroll">
          <div class="chat-thread" id="chat-log"></div>
        </div>
        <button type="button" class="chat-jump-bottom hidden" id="chat-jump-bottom" aria-label="Спуститься вниз" title="Вниз">
          <span class="chat-jump-bottom-badge hidden" id="chat-jump-bottom-badge"></span>
          <svg class="icon" viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
            <path fill="currentColor" d="M12 15.5 4.5 8 6 6.5l6 6 6-6L19.5 8z" />
          </svg>
        </button>
        <form class="chat-composer" id="chat-form">
          <div class="chat-composer-box">
            <div id="chat-reply-preview" class="chat-reply-preview hidden" aria-live="polite"></div>
            <textarea id="chat-input" rows="1" placeholder="Сообщение ассистенту…" aria-label="Сообщение"></textarea>
            <div class="chat-composer-bar">
              <span class="chat-hint muted">Enter — отправить · Shift+Enter — строка</span>
              <button type="submit" class="chat-send">Отправить</button>
            </div>
          </div>
        </form>
      </div>
    </section>`;
}

async function refreshChatLog() {
  const shouldFollow = chatStickToBottom;
  const data = await api(
    `/api/chat/messages?${chatChannelQuery(`after_id=${chatLastId}&limit=200`)}`,
  );
  setAgentBadge(data.agent_busy);
  const items = data.items || [];
  const thread = ensureChatThread();
  let added = 0;
  if (items.length && thread) {
    const newItems = items.filter((m) => m.id > chatLastId);
    added = newItems.length;
    chatLastId = Math.max(chatLastId, ...items.map((m) => m.id));
    if (newItems.length) {
      const trulyNewCount = newItems.filter((m) => m.id > chatKnownMaxId).length;
      chatKnownMaxId = Math.max(chatKnownMaxId, ...newItems.map((m) => m.id));
      if (!chatStickToBottom) {
        if (chatFirstUnreadId == null) chatFirstUnreadId = newItems[0].id;
        chatPendingNewCount += trulyNewCount;
        updateChatJumpButton();
      }
      thread.ingest(newItems);
    }
  }
  syncChatBusyUi(data.agent_busy, data.agent_progress || "", data.agents || null);
  if (shouldFollow) {
    chatDebugLog("refresh follow bottom", { added });
    chatScrollLog("refresh-follow", { added, chatStickToBottom });
    scheduleChatScrollFollow();
  }
  markActiveChatRead();
  refreshChatUnread();
}

async function loadChatView() {
  stopChatPoll();
  const loadSeq = ++chatLoadSeq;
  chatScrollBound = false;
  chatLastScrollTop = 0;
  chatUserScrolledSinceLoad = false;
  chatThread = null;
  chatVoiceController = null;
  chatReplyTo = null;
  chatLastId = 0;
  chatFirstUnreadId = null;
  chatPendingNewCount = 0;
  chatKnownMaxId = 0;
  clearChatRowHtmlCache();

  let unreadSnapshot = null;
  try {
    unreadSnapshot = await fetchChatUnreadSnapshot();
  } catch {
    /* без счётчиков открываем чат как обычно */
  }
  const readCursor = chatReadCursor(currentChatSlug);
  const unreadCount =
    readCursor == null ? 0 : Number(unreadSnapshot?.channels?.[currentChatSlug]) || 0;

  const saved = loadChatScrollState(chatScrollStorageKey());
  let data;
  /** @type {{ messageId: number, offsetPx: number } | null} */
  let restoreAnchor = null;
  let restoreUnread = false;
  let preferUnread = readCursor != null && unreadCount >= CHAT_NEW_JUMP_THRESHOLD;

  if (preferUnread) {
    const firstUnreadId = await fetchFirstUnreadId(readCursor);
    if (firstUnreadId) {
      chatStickToBottom = false;
      chatFirstUnreadId = firstUnreadId;
      chatPendingNewCount = unreadCount;
      data = await fetchChatAround(firstUnreadId, { afterLimit: 200 });
      restoreAnchor = { messageId: firstUnreadId, offsetPx: 12 };
      restoreUnread = true;
    } else {
      preferUnread = false;
    }
  }

  if (!preferUnread && saved?.mode === "anchor" && saved.messageId) {
    chatStickToBottom = false;
    const anchorId = Number(saved.messageId);
    data = await fetchChatAround(anchorId, {
      beforeLimit: CHAT_INITIAL_LIMIT,
      afterLimit: CHAT_INITIAL_LIMIT,
    });
    restoreAnchor = { messageId: anchorId, offsetPx: Number(saved.offsetPx) || 0 };
  } else if (!preferUnread) {
    chatStickToBottom = saved?.mode !== "anchor";
    data = await api(
      `/api/chat/messages?${chatChannelQuery(`latest=${CHAT_INITIAL_LIMIT}`)}`,
    );
  }

  if (chatFirstUnreadId == null && readCursor != null && unreadCount > 0) {
    const first = (data.items || []).find((m) => m.id > readCursor);
    if (first) chatFirstUnreadId = first.id;
  }
  if (chatStickToBottom) chatPendingNewCount = 0;
  else if (!chatPendingNewCount) chatPendingNewCount = unreadCount;

  if (data.items?.length) {
    chatLastId = Math.max(...data.items.map((m) => m.id));
  }
  chatKnownMaxId = Math.max(
    Number(unreadSnapshot?.max_ids?.[currentChatSlug]) || 0,
    chatLastId,
  );
  setAgentBadge(data.agent_busy);
  const main = document.getElementById("main");
  main.innerHTML = renderChat(data);
  const thread = ensureChatThread();
  if (thread) {
    thread.ingest(data.items || [], { hasMoreBefore: data.has_more_before ?? false });
  }
  syncChatBusyUi(data.agent_busy, data.agent_progress || "", data.agents || null);
  document.getElementById("chat-agents-strip")?.addEventListener("click", () => {
    navigateTo("agents").catch((e) => alert(e.message));
  });
  chatVoiceController = new ChatVoiceController(
    () => token(),
    undefined,
    () => currentChatSlug,
  );
  chatVoiceController.bind(document.getElementById("chat-scroll"));
  startChatScrollFollow();
  chatThread?.setFollowBottom(chatStickToBottom);
  if (chatScrollLogEnabled()) {
    console.info(
      "[chat-scroll] logging ON. Выключить: localStorage.removeItem('assistent_chat_scroll_log'); location.reload()",
    );
  }
  if (chatVoiceLogEnabled()) {
    console.info(
      "[chat-voice] logging ON. Выключить: localStorage.removeItem('assistent_chat_voice_log'); location.reload()",
    );
  }

  const reanchorUnread = (tries = 0) => {
    if (loadSeq !== chatLoadSeq) return;
    if (chatStickToBottom || chatUserScrolledSinceLoad) return;
    if (chatFirstUnreadId == null || !thread?.containsMessage(chatFirstUnreadId)) return;
    thread.scrollToMessage(chatFirstUnreadId, 12, { instant: true });
    if (isChatPinnedToBottom()) {
      chatStickToBottom = true;
      chatThread?.setFollowBottom(true);
    }
    updateChatJumpButton();
    // Высоты строк выше якоря догружаются асинхронно — держим якорь, пока вёрстка не устаканится.
    if (tries < 10) setTimeout(() => reanchorUnread(tries + 1), 200);
  };

  if (restoreAnchor && thread?.containsMessage(restoreAnchor.messageId)) {
    requestAnimationFrame(() => {
      thread.virtualize({
        anchorMessageId: restoreAnchor.messageId,
        anchorOffsetPx: restoreAnchor.offsetPx,
      });
      chatStickToBottom = restoreUnread ? false : isChatPinnedToBottom();
      chatThread?.setFollowBottom(chatStickToBottom);
      updateChatJumpButton();
      if (restoreUnread) reanchorUnread();
    });
  } else if (chatStickToBottom) {
    requestAnimationFrame(() => {
      scrollChatToBottom({ stick: true, smooth: false, instant: true });
      updateChatJumpButton();
    });
  } else if (restoreAnchor && thread) {
    requestAnimationFrame(() => {
      thread.scrollToMessage(restoreAnchor.messageId, restoreAnchor.offsetPx, { instant: true });
      chatStickToBottom = isChatPinnedToBottom();
      chatThread?.setFollowBottom(chatStickToBottom);
      updateChatJumpButton();
    });
  } else {
    updateChatJumpButton();
  }

  const chatInput = document.getElementById("chat-input");
  chatInput?.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && chatReplyTo) {
      ev.preventDefault();
      setChatReplyTo(null);
      return;
    }
    if (ev.key === "Enter" && !ev.shiftKey) {
      ev.preventDefault();
      document.getElementById("chat-form")?.requestSubmit();
    }
  });

  document.getElementById("chat-form")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const input = document.getElementById("chat-input");
    const text = input.value.trim();
    if (!text) return;
    const replyToId = chatReplyTo?.id ?? null;
    input.value = "";
    try {
      const sent = await api("/api/chat/send", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text,
          channel: currentChatSlug,
          ...(replyToId ? { reply_to_id: replyToId } : {}),
        }),
      });
      setChatReplyTo(null);
      setAgentBadge(sent.agent_busy);
      chatLastId = Math.max(chatLastId, sent.message?.id || 0);
      const thread = ensureChatThread();
      if (thread && sent.message) thread.ingest([sent.message]);
      syncChatBusyUi(sent.agent_busy, sent.agent_progress || "", sent.agents || null);
      markActiveChatRead();
      refreshChatUnread();
      scrollChatToBottom();
    } catch (e) {
      alert(e.message);
    }
  });

  document.getElementById("chat-jump-bottom")?.addEventListener("click", () => {
    chatPendingNewCount = 0;
    chatStickToBottom = true;
    scrollChatToBottom({ smooth: true });
    updateChatJumpButton();
  });

  setupChatContextMenu();

  document.querySelectorAll(".chat-channels--mobile [data-chat-channel]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const slug = btn.getAttribute("data-chat-channel");
      if (slug && CHAT_SLUGS.has(slug) && slug !== currentChatSlug) {
        switchChatChannel(slug).catch((e) => alert(e.message));
      }
    });
  });

  syncSidebarChatTree("chat", currentChatSlug);
  markActiveChatRead();
  refreshChatUnread();
  updateChatJumpButton();
  startChatPoll();
}

async function switchChatChannel(slug) {
  if (!CHAT_SLUGS.has(slug)) slug = DEFAULT_CHAT_SLUG;
  if (currentView === "chat" && slug === currentChatSlug) return;
  if (currentView === "chat") {
    markActiveChatRead();
    persistChatScrollIfActive();
  }
  currentChatSlug = slug;
  syncHistory("chat", { chatSlug: slug });
  updateSectionBar("chat");
  await loadChatView();
}

function modelOptionLabel(o) {
  return o.free ? `${o.label} · free` : `${o.label} · ${o.price || "платная"}`;
}

function formatLimit(n) {
  if (!n) return "—";
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(n % 1_000_000 ? 2 : 0)}M`;
  if (n >= 1000) return `${Math.round(n / 1000)}K`;
  return String(n);
}

function renderModelsPanel(models, loadError = "") {
  if (loadError || !models) {
    return `<div class="panel model-chains"><h3>Модели по сценариям</h3>
      <p class="muted">${escapeHtml(loadError || "Загрузка каталога моделей…")}</p></div>`;
  }
  const options = models.options || [];
  const optionIds = new Set(options.map((o) => o.id));
  const optHtml = (selected, allowEmpty) => {
    const missing =
      selected && !optionIds.has(selected)
        ? `<option value="${escapeHtml(selected)}" selected disabled>${escapeHtml(selected)} · вне предфильтра</option>`
        : "";
    return (
      `${missing}${allowEmpty ? `<option value="">— нет —</option>` : ""}` +
      options
        .map(
          (o) =>
            `<option value="${escapeHtml(o.id)}"${o.id === selected ? " selected" : ""}>${escapeHtml(modelOptionLabel(o))}</option>`,
        )
        .join("")
    );
  };
  const slotLabels = ["Основная", "Fallback 1", "Fallback 2", "Fallback 3"];
  const rows = (models.scenarios || [])
    .map((s) => {
      const chain = [s.primary || "", ...(s.fallbacks || [])];
      const selects = slotLabels
        .map(
          (label, i) =>
            `<label class="model-slot"><span>${label}</span><select data-model-scenario="${escapeHtml(s.id)}" data-model-slot="${i}">${optHtml(chain[i] || "", i > 0)}</select></label>`,
        )
        .join("");
      return `<div class="model-row" data-model-row="${escapeHtml(s.id)}">
        <div class="model-row-title"><strong>${escapeHtml(s.label)}</strong><span class="muted">${escapeHtml(s.desc || "")}</span></div>
        <div class="model-row-selects">${selects}</div>
      </div>`;
    })
    .join("");
  return `<div class="panel model-chains" id="model-chains-panel">
    <div class="model-chains-head">
      <h3>Модели по сценариям</h3>
      <span class="badge">${escapeHtml(models.runtime || "")}</span>
      <button type="button" class="btn-sm" id="btn-models-refresh">Обновить каталог</button>
      <button type="button" class="btn-sm" id="btn-models-filter">Доступные модели…</button>
      <span class="muted model-allowed-count">${models.allowed_custom ? `доступно ${options.length} из ${(models.all_options || []).length}` : "доступны все модели"}</span>
    </div>
    <p class="muted">Основная модель и до 3 fallback: при недоступности модели ход последовательно пробует следующую. Цены — за 1M токенов (вх/вых).</p>
    ${options.length ? `<form id="model-chains-form">${rows}
      <div class="actions"><button type="submit" class="btn-sm">Сохранить модели</button>
      <span id="model-chains-hint" class="muted hidden"></span></div></form>`
      : `<p class="muted">Нет доступных для выбора моделей — проверьте предфильтр («Доступные модели…») или обновите каталог.</p>`}
  </div>`;
}

function bindModelsPanel(models) {
  const panel = document.getElementById("model-chains-panel");
  if (!panel) return;
  const initial = {};
  (models?.scenarios || []).forEach((s) => {
    initial[s.id] = [s.primary || "", ...(s.fallbacks || [])];
  });
  panel.querySelectorAll("select[data-model-scenario]").forEach((sel) => {
    sel.addEventListener("change", () => {
      const row = sel.closest("[data-model-row]");
      if (!row || !sel.value) return;
      row.querySelectorAll("select[data-model-scenario]").forEach((other) => {
        if (other !== sel && other.value === sel.value) other.value = "";
      });
    });
  });
  document.getElementById("btn-models-refresh")?.addEventListener("click", async (ev) => {
    const btn = ev.currentTarget;
    btn.disabled = true;
    try {
      const fresh = await api("/api/settings/models?refresh=1");
      const host = document.getElementById("model-chains-panel");
      if (host) {
        const tmp = document.createElement("div");
        tmp.innerHTML = renderModelsPanel(fresh);
        host.replaceWith(tmp.firstElementChild);
        bindModelsPanel(fresh);
      }
    } catch (e) {
      alert(e.message);
      btn.disabled = false;
    }
  });
  document.getElementById("btn-models-filter")?.addEventListener("click", () => {
    if (models) openModelsFilterModal(models);
  });
  document.getElementById("model-chains-form")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const hint = document.getElementById("model-chains-hint");
    try {
      for (const [scenario, init] of Object.entries(initial)) {
        const selects = [...panel.querySelectorAll(`select[data-model-scenario="${scenario}"]`)].sort(
          (a, b) => Number(a.dataset.modelSlot) - Number(b.dataset.modelSlot),
        );
        const values = selects.map((s) => s.value || "");
        const chain = [values[0], ...values.slice(1).filter(Boolean)];
        if (JSON.stringify(chain) === JSON.stringify(init.filter(Boolean))) continue;
        await api("/api/settings/models", {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ scenario, primary: chain[0], fallbacks: chain.slice(1) }),
        });
        initial[scenario] = chain;
      }
      if (hint) {
        hint.textContent = "Сохранено.";
        hint.classList.remove("hidden");
      }
    } catch (e) {
      alert(e.message);
    }
  });
}

function refreshModelsPanelFromSnapshot(fresh) {
  const host = document.getElementById("model-chains-panel");
  if (!host) return;
  const tmp = document.createElement("div");
  tmp.innerHTML = renderModelsPanel(fresh);
  host.replaceWith(tmp.firstElementChild);
  bindModelsPanel(fresh);
}

function modelsFilterUsedIn(models, modelId) {
  const hits = [];
  for (const s of models.scenarios || []) {
    const chain = [s.primary || "", ...(s.fallbacks || [])].filter(Boolean);
    if (chain.includes(modelId)) hits.push(s.label);
  }
  return hits;
}

function renderModelsFilterModal(models) {
  const all = models.all_options || [];
  const allowed = models.allowed_custom ? new Set(models.allowed || []) : null;
  const rows = all
    .map((o) => {
      const used = modelsFilterUsedIn(models, o.id);
      const price = o.free
        ? `<span class="model-free-badge">free</span>`
        : escapeHtml(o.price || "платная");
      const tiers = o.cost_tiers > 1 ? ` <span class="muted">(+тиры)</span>` : "";
      return `<label class="model-filter-row" data-model-filter-row="${escapeHtml(o.id.toLowerCase())} ${escapeHtml(o.label.toLowerCase())}">
        <input type="checkbox" data-model-allowed="${escapeHtml(o.id)}" ${!allowed || allowed.has(o.id) ? "checked" : ""} />
        <span class="model-filter-main"><strong>${escapeHtml(o.label)}</strong>
          <span class="muted model-filter-id">${escapeHtml(o.id)}</span></span>
        <span class="model-filter-price">${price}${tiers}</span>
        <span class="model-filter-limits muted">конт. ${formatLimit(o.context_limit)} · вых. ${formatLimit(o.output_limit)}</span>
        <span class="model-filter-used">${used.length ? `<span class="badge">в цепочках: ${escapeHtml(used.join(", "))}</span>` : ""}</span>
      </label>`;
    })
    .join("");
  return `<p class="muted">Глобальный предфильтр: в списках выбора сценариев останутся только отмеченные модели.
    Цены — за 1M токенов (вх/вых) из каталога OpenCode. Уже сохранённые цепочки продолжат работать,
    даже если модель здесь снята.</p>
    <div class="model-filter-tools">
      <input type="search" id="model-filter-search" placeholder="Поиск по моделям…" />
      <button type="button" class="btn-sm" id="model-filter-all">Все</button>
      <button type="button" class="btn-sm" id="model-filter-free">Только free</button>
      <button type="button" class="btn-sm" id="model-filter-reset">Сбросить фильтр</button>
    </div>
    <p class="muted" id="model-filter-count"></p>
    <div class="model-filter-list">${rows || '<p class="muted">Каталог пуст.</p>'}</div>
    <div class="actions">
      <button type="button" class="btn-sm" id="model-filter-save">Сохранить</button>
      <button type="button" class="btn-sm btn-secondary" data-models-modal-close>Отмена</button>
      <span id="model-filter-hint" class="muted hidden"></span>
    </div>`;
}

let modelsFilterEscBound = false;
function closeModelsFilterModal() {
  const modal = document.getElementById("models-filter-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  modal.setAttribute("aria-hidden", "true");
  document.body.classList.remove("ui-modal-open");
}

function openModelsFilterModal(models) {
  const modal = document.getElementById("models-filter-modal");
  const mount = document.getElementById("models-filter-mount");
  if (!modal || !mount) return;
  mount.innerHTML = renderModelsFilterModal(models);
  if (!modelsFilterEscBound) {
    modelsFilterEscBound = true;
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && !document.getElementById("models-filter-modal")?.classList.contains("hidden")) {
        closeModelsFilterModal();
      }
    });
  }
  modal.classList.remove("hidden");
  modal.setAttribute("aria-hidden", "false");
  document.body.classList.add("ui-modal-open");

  let resetAll = false;
  const boxes = () => [...mount.querySelectorAll("input[data-model-allowed]")];
  const countEl = document.getElementById("model-filter-count");
  const updateCount = () => {
    const checked = boxes().filter((b) => b.checked).length;
    if (countEl) countEl.textContent = resetAll ? "Предфильтр будет сброшен: доступны все модели." : `Выбрано ${checked} из ${boxes().length}`;
  };
  updateCount();
  mount.querySelectorAll("[data-models-modal-close]").forEach((el) =>
    el.addEventListener("click", closeModelsFilterModal),
  );
  boxes().forEach((b) => b.addEventListener("change", () => { resetAll = false; updateCount(); }));
  document.getElementById("model-filter-search")?.addEventListener("input", (ev) => {
    const q = ev.target.value.trim().toLowerCase();
    mount.querySelectorAll("[data-model-filter-row]").forEach((row) => {
      row.classList.toggle("hidden", !!q && !row.dataset.modelFilterRow.includes(q));
    });
  });
  document.getElementById("model-filter-all")?.addEventListener("click", () => {
    resetAll = false;
    boxes().forEach((b) => { b.checked = true; });
    updateCount();
  });
  document.getElementById("model-filter-free")?.addEventListener("click", () => {
    resetAll = false;
    boxes().forEach((b) => {
      const row = b.closest("[data-model-filter-row]");
      b.checked = !!row?.querySelector(".model-free-badge");
    });
    updateCount();
  });
  document.getElementById("model-filter-reset")?.addEventListener("click", () => {
    resetAll = true;
    boxes().forEach((b) => { b.checked = true; });
    updateCount();
  });
  document.getElementById("model-filter-save")?.addEventListener("click", async () => {
    const hint = document.getElementById("model-filter-hint");
    const ids = boxes().filter((b) => b.checked).map((b) => b.dataset.modelAllowed);
    const allIds = (models.all_options || []).map((o) => o.id);
    const payload = resetAll || ids.length === allIds.length ? { ids: null } : { ids };
    if (!resetAll && ids.length === 0) {
      if (hint) {
        hint.textContent = "Нельзя сохранить пустой список: отметьте хотя бы одну модель или сбросьте фильтр.";
        hint.classList.remove("hidden");
      }
      return;
    }
    try {
      await api("/api/settings/models/allowed", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      closeModelsFilterModal();
      const fresh = await api("/api/settings/models");
      refreshModelsPanelFromSnapshot(fresh);
    } catch (e) {
      alert(e.message);
    }
  });
}

function renderSettingsField(field) {
  const id = `set-${field.key}`;
  if (field.kind === "bool01") {
    const on = field.value === "1" || field.value === "true";
    return `<label class="settings-row" for="${id}"><span>${escapeHtml(field.key)}</span>
      <select id="${id}" data-setting-key="${escapeHtml(field.key)}">
        <option value="1" ${on ? "selected" : ""}>1 (да)</option>
        <option value="0" ${!on ? "selected" : ""}>0 (нет)</option>
      </select></label>`;
  }
  return `<label class="settings-row" for="${id}"><span>${escapeHtml(field.key)}</span>
    <input id="${id}" data-setting-key="${escapeHtml(field.key)}" value="${escapeHtml(field.value || "")}" /></label>`;
}

function renderSettings(data, mcp) {
  const groups = (data.groups || [])
    .map(
      (g) => `<section class="settings-group"><h3>${escapeHtml(g.title)}</h3>
      ${(g.fields || []).map(renderSettingsField).join("")}</section>`,
    )
    .join("");
  const readonly = Object.entries(data.readonly || {})
    .map(([k, v]) => `<tr><th scope="row">${escapeHtml(k)}</th><td><code>${escapeHtml(v)}</code></td></tr>`)
    .join("");
  const masked = (data.masked_secrets || [])
    .map((m) => `<tr><th scope="row">${escapeHtml(m.key)}</th><td>${escapeHtml(m.display)}</td></tr>`)
    .join("");
  const mcpRows = ["api", "harness_worker", "suggest_worker"]
    .map((name) => {
      const row = mcp[name] || {};
      const ok =
        row.ok === true ? "OK" : row.ok === false ? "FAIL" : "—";
      const cls = row.ok === true ? "ok" : row.ok === false ? "err" : "muted";
      return `<tr><td>${escapeHtml(name)}</td><td class="${cls}">${ok}</td><td class="clip">${escapeHtml(row.detail || "")}</td></tr>`;
    })
    .join("");
  return `
    ${renderDisplayPrefsPanel({ idPrefix: "settings-pref" })}
    <div id="model-chains-mount">${renderModelsPanel(data.models || null, data.models_error || "")}</div>
    <div class="panel">
    <p class="muted">Правка whitelist в <code>${escapeHtml(data.env_path || ".env")}</code>. Секреты не редактируются.</p>
    <form id="settings-form">${groups}
      <p id="settings-hint" class="muted hidden"></p>
    </form>
    </div>
    <div class="panel"><h3>Только чтение</h3>
    <div class="table-shell table-shell--compact">${readonly ? `<table class="stats ui-table"><tbody>${readonly}</tbody></table>` : '<p class="muted">—</p>'}</div>
    <h3>Секреты (маска)</h3>
    <div class="table-shell table-shell--compact">${masked ? `<table class="stats ui-table"><tbody>${masked}</tbody></table>` : '<p class="muted">—</p>'}</div>
    </div>
    <div class="panel"><h3>MCP / сервисы</h3>
    <div class="table-shell"><table class="ui-table" id="mcp-table"><thead><tr><th>Сервис</th><th></th><th>Детали</th></tr></thead><tbody>${mcpRows}</tbody></table></div>
    <p class="muted">Состояние API, харнес-воркера (opencode) и воркера подсказок.</p>
    </div>`;
}

function bindSettingsForm() {
  document.getElementById("settings-form")?.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const values = {};
    document.querySelectorAll("[data-setting-key]").forEach((el) => {
      values[el.getAttribute("data-setting-key")] = el.value;
    });
    const hint = document.getElementById("settings-hint");
    try {
      const res = await api("/api/settings", {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ values }),
      });
      if (hint) {
        const units = (res.restart_hints || []).join(", ");
        hint.textContent = units
          ? `Сохранено. Перезапустите: ${units}`
          : "Сохранено.";
        hint.classList.remove("hidden");
      }
    } catch (e) {
      alert(e.message);
    }
  });
}

async function loadSettingsView(fullMcp = false) {
  stopChatPoll();
  const [settingsResult, modelsResult] = await Promise.allSettled([
    api("/api/settings"),
    api("/api/settings/models"),
  ]);
  if (settingsResult.status === "rejected") throw settingsResult.reason;
  const settings = settingsResult.value;
  if (modelsResult.status === "fulfilled") settings.models = modelsResult.value;
  else settings.models_error = `Не удалось загрузить каталог моделей: ${modelsResult.reason?.message || ""}`;
  const main = document.getElementById("main");
  main.innerHTML = renderSettings(settings, {
    api: { ok: null, detail: "…" },
    harness_worker: { ok: null, detail: "…" },
    suggest_worker: { ok: null, detail: "…" },
  });
  bindSettingsForm();
  bindModelsPanel(settings.models || null);
  wireDisplayPrefs("settings-pref");
  const mcp = await api(
    fullMcp ? "/api/settings/mcp-status?full=1" : "/api/settings/mcp-status",
  );
  const table = document.getElementById("mcp-table");
  if (table) {
    const tbody = table.querySelector("tbody");
    if (tbody) {
      tbody.innerHTML = ["api", "harness_worker", "suggest_worker"]
        .map((name) => {
          const row = mcp[name] || {};
          const ok =
            row.ok === true ? "OK" : row.ok === false ? "FAIL" : "—";
          const cls = row.ok === true ? "ok" : row.ok === false ? "err" : "muted";
          return `<tr><td>${escapeHtml(name)}</td><td class="${cls}">${ok}</td><td class="clip">${escapeHtml(row.detail || "")}</td></tr>`;
        })
        .join("");
    }
  }
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

let currentView = "queues";

const VALID_VIEWS = ["queues", "chat", "agents", "settings", "status", "usage"];

const VIEW_PATHS = {
  queues: "/queues",
  agents: "/agents",
  settings: "/settings",
  status: "/status",
  usage: "/usage",
};

function chatPathForSlug(slug) {
  const s = CHAT_SLUGS.has(slug) ? slug : DEFAULT_CHAT_SLUG;
  return `/chat/${s}`;
}

function chatSlugFromPath(pathname) {
  const path = pathname.replace(/\/$/, "") || "/";
  if (path === "/chat") return DEFAULT_CHAT_SLUG;
  if (path.startsWith("/chat/")) {
    const slug = path.slice("/chat/".length).split("/")[0];
    return CHAT_SLUGS.has(slug) ? slug : DEFAULT_CHAT_SLUG;
  }
  return DEFAULT_CHAT_SLUG;
}

const SECTION_META = {
  queues: {
    title: "Очереди",
    desc: "Сообщения мессенджеров, диалоги, подсказки и воркеры",
  },
  agents: {
    title: "Агенты",
    desc: "Активные воркеры: таймер и развёрнутый лог каждого",
  },
  chat: {
    title: "Чат",
    desc: "Диалог с AI-агентом через харнес-воркер (opencode)",
  },
  settings: {
    title: "Настройки",
    desc: "Runtime-параметры и проверка MCP",
  },
  status: {
    title: "Статус",
    desc: "Процессы демо и логи харнес-воркера",
  },
  usage: {
    title: "Токены",
    desc: "События LLM: ходы агента и подсказки",
  },
};

function viewFromPath(pathname) {
  const path = pathname.replace(/\/$/, "") || "/";
  if (path === "/") return "queues";
  if (path === "/chat" || path.startsWith("/chat/")) return "chat";
  const segment = path.slice(1);
  return VALID_VIEWS.includes(segment) ? segment : "queues";
}

function updateSectionBar(view) {
  let meta = SECTION_META[view] || SECTION_META.queues;
  if (view === "chat") {
    const ch = chatMetaForSlug(currentChatSlug);
    meta = { title: ch.title, desc: ch.desc };
  }
  const titleEl = document.getElementById("section-title");
  const descEl = document.getElementById("section-desc");
  if (titleEl) titleEl.textContent = meta.title;
  if (descEl) descEl.textContent = meta.desc;
  document.title = `${meta.title} · Inbox Control`;
  document.querySelectorAll(".section-action").forEach((el) => {
    el.classList.toggle("hidden", el.dataset.section !== view);
  });
}

function syncHistory(view, { replace = false, chatSlug = null } = {}) {
  const path =
    view === "chat"
      ? chatPathForSlug(chatSlug || currentChatSlug)
      : VIEW_PATHS[view] || VIEW_PATHS.queues;
  const state = { view, chatSlug: view === "chat" ? chatSlug || currentChatSlug : null };
  if (replace) {
    history.replaceState(state, "", path);
  } else if (location.pathname !== path) {
    history.pushState(state, "", path);
  }
}

let sectionBarBound = false;

function bindSectionBarActionsOnce() {
  if (sectionBarBound) return;
  sectionBarBound = true;

  document.getElementById("btn-refresh-queues")?.addEventListener("click", () => {
    refreshQueuesView().catch((e) => alert(e.message));
  });

  document.getElementById("btn-refresh-usage")?.addEventListener("click", () => {
    refreshUsageView().catch((e) => alert(e.message));
  });

  document.getElementById("btn-chat-appearance")?.addEventListener("click", openChatPrefsModal);

  document.getElementById("btn-chat-stop")?.addEventListener("click", async () => {
    try {
      await api("/api/agent/stop", { method: "POST" });
      if (currentView === "chat") await refreshChatLog();
      else await reloadCurrentView();
    } catch (e) {
      alert(e.message);
    }
  });

  document.getElementById("btn-settings-save")?.addEventListener("click", () => {
    document.getElementById("settings-form")?.requestSubmit();
  });

  document.getElementById("btn-mcp-recheck")?.addEventListener("click", async () => {
    const btn = document.getElementById("btn-mcp-recheck");
    if (btn) btn.disabled = true;
    try {
      await loadSettingsView(true);
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  document.getElementById("btn-refresh-status")?.addEventListener("click", () => reloadCurrentView());

  document.getElementById("btn-stop-agent")?.addEventListener("click", async () => {
    try {
      await api("/api/agent/stop", { method: "POST" });
      await reloadCurrentView();
    } catch (e) {
      alert(e.message);
    }
  });
}

async function reloadCurrentView() {
  if (currentView === "status" && document.getElementById("status-logs-pre")) {
    try {
      await refreshStatusData();
    } catch {
      await loadView("status", { skipHistory: true });
    }
    return;
  }
  await loadView(currentView, { skipHistory: true });
}

function navigateTo(view) {
  if (!VALID_VIEWS.includes(view)) view = "queues";
  syncHistory(view, { chatSlug: view === "chat" ? currentChatSlug : null });
  return loadView(view, { skipHistory: true });
}

function navigateToChat(slug) {
  currentChatSlug = CHAT_SLUGS.has(slug) ? slug : DEFAULT_CHAT_SLUG;
  syncHistory("chat", { chatSlug: currentChatSlug });
  return loadView("chat", { skipHistory: true });
}

async function loadView(name, { skipHistory = false } = {}) {
  if (!VALID_VIEWS.includes(name)) name = "queues";
  if (currentView === "chat" && name !== "chat") {
    markActiveChatRead();
    persistChatScrollIfActive();
  }
  currentView = name;
  if (!skipHistory) syncHistory(name, { chatSlug: name === "chat" ? currentChatSlug : null });
  updateSectionBar(name);
  if (name !== "chat") {
    stopChatPoll();
  }
  if (name !== "status") {
    stopStatusPoll();
  }
  if (name !== "agents") {
    stopAgentsPoll();
  }
  document.querySelectorAll(".nav-btn").forEach((b) => {
    const isChat = b.dataset.view === "chat";
    b.classList.toggle("active", !isChat && b.dataset.view === name);
    b.classList.toggle("nav-btn--section", isChat && name === "chat");
  });
  syncSidebarChatTree(name);
  const main = document.getElementById("main");
  main.classList.toggle("main--chat", name === "chat");
  main.classList.toggle("main--status", name === "status");
  main.innerHTML = `<p class="muted">Загрузка…</p>`;
  try {
    if (name === "queues") {
      await refreshQueuesView();
    } else if (name === "status") {
      await loadStatusView();
    } else if (name === "chat") {
      await loadChatView();
    } else if (name === "agents") {
      await loadAgentsView();
    } else if (name === "settings") {
      await loadSettingsView();
    } else if (name === "usage") {
      await loadUsageView();
    }
  } catch (e) {
    main.innerHTML = `<p class="error">${escapeHtml(e.message)}</p>`;
  }
}

function bindStatusActions() {
  document.querySelectorAll("[data-restart]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const unit = btn.getAttribute("data-restart");
      if (!confirm(`Restart ${unit}?`)) return;
      const doRestart = async (force) => {
        await api(`/api/services/${encodeURIComponent(unit)}/restart`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ force }),
        });
        await reloadCurrentView();
      };
      try {
        await doRestart(false);
      } catch (e) {
        if (unit === "harness-worker" && e.message.includes("processing")) {
          if (confirm("Agentd занят + vacancy processing. Force restart?")) {
            try {
              await doRestart(true);
            } catch (e2) {
              alert(e2.message);
            }
            return;
          }
        }
        alert(e.message);
      }
    });
  });
}

async function openAppAtCurrentPath() {
  showApp();
  ensureSidebarChatTree();
  startChatUnreadPoll();
  bindSectionBarActionsOnce();
  const view = viewFromPath(location.pathname);
  if (view === "chat") currentChatSlug = chatSlugFromPath(location.pathname);
  syncHistory(view, { replace: true, chatSlug: currentChatSlug });
  await loadView(view, { skipHistory: true });
}

async function tryBootstrap() {
  applyDisplayPrefs();
  if (!token()) {
    showGate();
    return;
  }
  try {
    // Без префетча /api/queues/summary: openApp->loadView->refreshQueuesView
    // запрашивает его первым же делом — раньше был дубль, т.е. лишний
    // последовательный RTT до первого экрана. 401 обрабатывает сам api().
    await openAppAtCurrentPath();
  } catch {
    showGate();
  }
}

document.getElementById("token-save")?.addEventListener("click", async () => {
  const input = document.getElementById("token-input");
  const err = document.getElementById("gate-error");
  setToken(input.value.trim());
  err.classList.add("hidden");
  try {
    await api("/api/queues/summary");
    await openAppAtCurrentPath();
  } catch (e) {
    setToken("");
    err.textContent = e.message;
    err.classList.remove("hidden");
  }
});

document.getElementById("logout")?.addEventListener("click", () => {
  stopChatUnreadPoll();
  setToken("");
  history.replaceState({}, "", "/");
  showGate();
});

document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    if (btn.dataset.view === "chat") navigateToChat(currentChatSlug || DEFAULT_CHAT_SLUG);
    else navigateTo(btn.dataset.view);
  });
});

window.addEventListener("popstate", () => {
  if (!token()) return;
  const view = viewFromPath(location.pathname);
  if (view === "chat") currentChatSlug = chatSlugFromPath(location.pathname);
  loadView(view, { skipHistory: true });
});

let uiVisibilityBound = false;

function resumePollForCurrentView() {
  if (document.hidden) return;
  if (currentView === "chat") {
    refreshChatLog().catch(() => {});
    startChatPoll();
  } else if (currentView === "status") {
    refreshStatusData().catch(() => {});
    startStatusPoll();
  } else if (currentView === "agents") {
    refreshAgentsView({ quiet: true }).catch(() => {});
    startAgentsPoll();
  }
}

function bindUiVisibilityOnce() {
  if (uiVisibilityBound) return;
  uiVisibilityBound = true;
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopChatPoll();
      stopStatusPoll();
      stopAgentsPoll();
      stopChatUnreadPoll();
      return;
    }
    startChatUnreadPoll();
    resumePollForCurrentView();
  });
}

bindUiVisibilityOnce();

tryBootstrap();
