/** Курсоры прочитанности чатов Control UI (localStorage) + бейджи в навигации. */

export const CHAT_READ_STORAGE_KEY = "inbox_chat_read_v1";

export function loadChatReadCursors() {
  try {
    const raw = localStorage.getItem(CHAT_READ_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return {};
    const out = {};
    for (const [k, v] of Object.entries(parsed)) {
      const n = Number(v);
      if (Number.isFinite(n) && n >= 0) out[k] = Math.floor(n);
    }
    return out;
  } catch {
    return {};
  }
}

export function saveChatReadCursors(cursors) {
  try {
    localStorage.setItem(CHAT_READ_STORAGE_KEY, JSON.stringify(cursors));
  } catch {
    /* ignore quota */
  }
}

/** Первый визит: не считать историю непрочитанной — курсор = max id. */
export function applyReadBaseline(maxIds, slugs) {
  const cursors = loadChatReadCursors();
  let changed = false;
  for (const slug of slugs) {
    if (Object.prototype.hasOwnProperty.call(cursors, slug)) continue;
    cursors[slug] = Number(maxIds?.[slug]) || 0;
    changed = true;
  }
  if (changed) saveChatReadCursors(cursors);
  return changed;
}

/** Курсор прочитанного для чата или null, если визит ещё не был отмечен. */
export function chatReadCursor(slug) {
  const cursors = loadChatReadCursors();
  if (!Object.prototype.hasOwnProperty.call(cursors, slug)) return null;
  return Number(cursors[slug]) || 0;
}

export function markChatReadCursor(slug, messageId) {
  const id = Number(messageId);
  if (!slug || !Number.isFinite(id) || id <= 0) return;
  const cursors = loadChatReadCursors();
  const prev = cursors[slug] ?? 0;
  if (id <= prev) return;
  cursors[slug] = id;
  saveChatReadCursors(cursors);
}

export function formatUnreadCount(n) {
  const v = Number(n) || 0;
  if (v <= 0) return "";
  if (v > 99) return "99+";
  return String(v);
}

export function applyChatUnreadBadges(perChannel, total) {
  document.querySelectorAll("[data-unread-for]").forEach((el) => {
    const slug = el.getAttribute("data-unread-for");
    const n = slug ? Number(perChannel?.[slug]) || 0 : 0;
    const label = formatUnreadCount(n);
    el.textContent = label;
    el.classList.toggle("hidden", !label);
    el.setAttribute("aria-label", label ? `Непрочитано: ${n}` : "");
    el.setAttribute("aria-hidden", label ? "false" : "true");
  });
  const navTotal = document.querySelector("[data-unread-total]");
  if (navTotal) {
    const t = Number(total);
    const effective = Number.isFinite(t)
      ? t
      : Object.values(perChannel || {}).reduce((acc, v) => acc + (Number(v) || 0), 0);
    const label = formatUnreadCount(effective);
    navTotal.textContent = label;
    navTotal.classList.toggle("hidden", !label);
    navTotal.setAttribute("aria-label", label ? `Непрочитано в чатах: ${effective}` : "");
    navTotal.setAttribute("aria-hidden", label ? "false" : "true");
  }
}

export function ensureChatNavUnreadBadge() {
  const chatBtn = document.querySelector('.nav-btn[data-view="chat"]');
  if (!chatBtn || chatBtn.querySelector("[data-unread-total]")) return;
  chatBtn.classList.add("nav-btn--with-badge");
  chatBtn.insertAdjacentHTML(
    "beforeend",
    '<span class="chat-unread-badge chat-unread-badge--nav hidden" data-unread-total aria-hidden="true"></span>',
  );
}