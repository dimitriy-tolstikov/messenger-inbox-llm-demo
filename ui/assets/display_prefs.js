/** Локальные настройки оформления SPA (только браузер). */
const STORAGE_KEY = "inbox_ui_display_prefs";

export const DISPLAY_PREF_DEFAULTS = {
  theme: "dark",
  chatFontSize: 17,
  chatLineHeight: 1.58,
  chatMessageGap: 14,
  chatBubblePad: 14,
  chatThreadMax: 52,
  chatFontFamily: "system",
  uiTableFontSize: 15,
};

const FONT_FAMILIES = {
  system: 'system-ui, -apple-system, "Segoe UI", sans-serif',
  serif: 'Georgia, "Times New Roman", serif',
  mono: 'ui-monospace, "Cascadia Code", "SF Mono", monospace',
};

export function loadDisplayPrefs() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return { ...DISPLAY_PREF_DEFAULTS };
    const parsed = JSON.parse(raw);
    return { ...DISPLAY_PREF_DEFAULTS, ...parsed };
  } catch {
    return { ...DISPLAY_PREF_DEFAULTS };
  }
}

export function saveDisplayPrefs(prefs) {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs));
  applyDisplayPrefs(prefs);
}

export function applyDisplayPrefs(prefs = loadDisplayPrefs()) {
  const root = document.documentElement;
  const theme = prefs.theme === "light" ? "light" : "dark";
  root.setAttribute("data-theme", theme);
  root.style.setProperty("--chat-font-size", `${Number(prefs.chatFontSize)}px`);
  root.style.setProperty("--chat-line-height", String(prefs.chatLineHeight));
  root.style.setProperty("--chat-msg-gap", `${Number(prefs.chatMessageGap)}px`);
  root.style.setProperty("--chat-bubble-px", `${Number(prefs.chatBubblePad)}px`);
  root.style.setProperty("--chat-bubble-py", `${Math.max(8, Number(prefs.chatBubblePad) - 2)}px`);
  root.style.setProperty("--chat-thread-max", `${Number(prefs.chatThreadMax)}rem`);
  root.style.setProperty(
    "--chat-font-family",
    FONT_FAMILIES[prefs.chatFontFamily] || FONT_FAMILIES.system,
  );
  root.style.setProperty("--ui-table-font-size", `${Number(prefs.uiTableFontSize)}px`);
}

export function renderDisplayPrefsFields(prefs, idPrefix = "pref") {
  const p = { ...DISPLAY_PREF_DEFAULTS, ...prefs };
  const range = (key, label, min, max, step, unit = "") => `
    <label class="settings-row settings-row--range" for="${idPrefix}-${key}">
      <span>${label}</span>
      <span class="range-field">
        <input type="range" id="${idPrefix}-${key}" data-pref-key="${key}"
          min="${min}" max="${max}" step="${step}" value="${p[key]}" />
        <output data-pref-out="${key}">${p[key]}${unit}</output>
      </span>
    </label>`;
  return `
    <label class="settings-row" for="${idPrefix}-theme">
      <span>Тема</span>
      <select id="${idPrefix}-theme" data-pref-key="theme">
        <option value="dark" ${p.theme === "dark" ? "selected" : ""}>Тёмная</option>
        <option value="light" ${p.theme === "light" ? "selected" : ""}>Светлая</option>
      </select>
    </label>
    ${range("chatFontSize", "Шрифт чата", 14, 22, 1, " px")}
    ${range("chatLineHeight", "Межстрочный интервал", 1.35, 1.85, 0.05, "")}
    ${range("chatMessageGap", "Отступ между сообщениями", 4, 32, 2, " px")}
    ${range("chatBubblePad", "Поля внутри пузыря", 8, 28, 2, " px")}
    ${range("chatThreadMax", "Ширина ленты (rem)", 36, 64, 2, "")}
    ${range("uiTableFontSize", "Шрифт таблиц", 13, 18, 1, " px")}
    <label class="settings-row" for="${idPrefix}-chatFontFamily">
      <span>Шрифт чата</span>
      <select id="${idPrefix}-chatFontFamily" data-pref-key="chatFontFamily">
        <option value="system" ${p.chatFontFamily === "system" ? "selected" : ""}>Системный</option>
        <option value="serif" ${p.chatFontFamily === "serif" ? "selected" : ""}>Serif</option>
        <option value="mono" ${p.chatFontFamily === "mono" ? "selected" : ""}>Моноширинный</option>
      </select>
    </label>`;
}

export function readDisplayPrefsFromForm(root = document) {
  const prefs = { ...loadDisplayPrefs() };
  root.querySelectorAll("[data-pref-key]").forEach((el) => {
    const key = el.getAttribute("data-pref-key");
    if (!key) return;
    if (el.type === "range" || el.tagName === "SELECT") {
      if (el.tagName === "SELECT") prefs[key] = el.value;
      else if (key === "chatLineHeight") prefs[key] = parseFloat(el.value);
      else prefs[key] = Number(el.value);
    }
  });
  return prefs;
}

export function bindDisplayPrefsForm(root = document, onChange) {
  const syncOutputs = () => {
    root.querySelectorAll("[data-pref-key]").forEach((el) => {
      const key = el.getAttribute("data-pref-key");
      const out = root.querySelector(`[data-pref-out="${key}"]`);
      if (!out || el.type !== "range") return;
      const unit =
        key === "chatLineHeight"
          ? ""
          : key === "chatThreadMax"
            ? " rem"
            : " px";
      out.textContent = `${el.value}${unit}`;
    });
  };
  const applyLive = () => {
    syncOutputs();
    const prefs = readDisplayPrefsFromForm(root);
    applyDisplayPrefs(prefs);
    onChange?.(prefs);
  };
  root.querySelectorAll("[data-pref-key]").forEach((el) => {
    el.addEventListener("input", applyLive);
    el.addEventListener("change", applyLive);
  });
  syncOutputs();
}
