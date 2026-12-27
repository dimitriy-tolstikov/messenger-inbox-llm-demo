/** Виртуализированная лента чата: окно DOM + подгрузка старых сообщений. */

export const CHAT_SCROLL_STORAGE_KEY = "inbox_chat_scroll_v1";
export const CHAT_INITIAL_LIMIT = 50;
export const CHAT_PAGE_LIMIT = 40;

const EST_ROW_H = 96;
const CHAT_VDOM_MAX = 90;
const CHAT_VDOM_OVERSCAN_ROWS = 10;
const CHAT_LOAD_EDGE_PX = 320;
/** Порог «у самого низа» для isPinnedToBottom (не для авто-pin при виртуализации). */
const CHAT_PIN_BOTTOM_PX = 4;

/** Подробный лог скролла/виртуализации в консоль (info/warn). Включить: localStorage inbox_chat_scroll_log=1 */
export function chatScrollLogEnabled() {
  try {
    return localStorage.getItem("inbox_chat_scroll_log") === "1";
  } catch {
    return false;
  }
}

let chatScrollLogSeq = 0;

export function chatScrollLog(event, detail = {}) {
  if (!chatScrollLogEnabled()) return;
  chatScrollLogSeq += 1;
  const payload = { seq: chatScrollLogSeq, t: performance.now().toFixed(1), ...detail };
  const line = `[chat-scroll] ${event}`;
  if (event.includes("warn") || event.includes("adjust")) {
    console.warn(line, payload);
  } else {
    console.info(line, payload);
  }
}

export function chatDebugEnabled() {
  try {
    return localStorage.getItem("inbox_chat_debug") === "1";
  } catch {
    return false;
  }
}

export function chatDebugLog(...args) {
  if (chatDebugEnabled() || chatScrollLogEnabled()) {
    console.debug("[chat-thread]", ...args);
  }
}

function chatMsgGapPx() {
  const raw = getComputedStyle(document.documentElement).getPropertyValue("--chat-msg-gap").trim();
  const n = parseFloat(raw);
  return Number.isFinite(n) ? n : 14;
}

export function loadChatScrollState(storageKey = CHAT_SCROLL_STORAGE_KEY) {
  try {
    const raw = sessionStorage.getItem(storageKey);
    if (!raw) return null;
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

export function saveChatScrollState(state, storageKey = CHAT_SCROLL_STORAGE_KEY) {
  try {
    sessionStorage.setItem(storageKey, JSON.stringify(state));
  } catch {
    /* ignore quota */
  }
}

export class ChatThread {
  /**
   * @param {{
   *   logEl: HTMLElement,
   *   scrollEl: HTMLElement,
   *   renderRow: (m: object) => string,
   *   emptyHtml: string,
   *   onNeedOlder?: () => void,
   *   onRowsEvicted?: (ids: number[]) => void,
   * }} opts
   */
  constructor({ logEl, scrollEl, renderRow, emptyHtml, onNeedOlder, onRowsEvicted }) {
    this.logEl = logEl;
    this.scrollEl = scrollEl;
    this.renderRow = renderRow;
    this.emptyHtml = emptyHtml;
    this.onNeedOlder = onNeedOlder;
    this.onRowsEvicted = onRowsEvicted;
    this.messages = new Map();
    /** @type {number[] | null} prefix[i] = Y начала строки i; prefix[n] = полная высота */
    this._prefix = null;
    this._prefixDirty = true;
    /** @type {number[]} */
    this.ids = [];
    this.hasMoreBefore = false;
    this.loadingBefore = false;
    /** @type {Map<number, number>} */
    this.heights = new Map();
    /** @type {Set<number>} */
    this.rendered = new Set();
    this.maxId = 0;
    this.vpadTop = null;
    this.vlist = null;
    this.vpadBottom = null;
    this._virtualRaf = null;
    this._scrollBound = false;
    this._suppressScroll = false;
    /** Явное следование за низом (новые сообщения / стриминг), не по slack-порогу scroll. */
    this._followBottom = false;
    this._skipScrollMaintain = false;
    this._ro = null;
    /** Счётчик подряд programmatic scrollTop (корреляция с scroll anchoring disabled). */
    this._progScrollStreak = 0;
    this._progScrollTotalDelta = 0;
    this._ensureStructure();
  }

  setFollowBottom(on) {
    const next = !!on;
    if (next !== this._followBottom) {
      chatScrollLog("followBottom", { from: this._followBottom, to: next });
    }
    this._followBottom = next;
  }

  _scrollMetrics() {
    const sc = this.scrollEl;
    return {
      scrollTop: sc.scrollTop,
      scrollHeight: sc.scrollHeight,
      clientHeight: sc.clientHeight,
      distBottom: sc.scrollHeight - sc.scrollTop - sc.clientHeight,
    };
  }

  _ensureStructure() {
    if (this.vlist) return;
    this.logEl.innerHTML = "";
    this.vpadTop = document.createElement("div");
    this.vpadTop.className = "chat-vpad chat-vpad--top";
    this.vpadTop.id = "chat-vpad-top";
    this.vlist = document.createElement("div");
    this.vlist.className = "chat-vlist";
    this.vlist.id = "chat-vlist";
    this.vpadBottom = document.createElement("div");
    this.vpadBottom.className = "chat-vpad chat-vpad--bottom";
    this.vpadBottom.id = "chat-vpad-bottom";
    this.typingSlot = document.createElement("div");
    this.typingSlot.className = "chat-typing-slot";
    this.typingSlot.id = "chat-typing-slot";
    this.logEl.append(this.vpadTop, this.vlist, this.vpadBottom, this.typingSlot);

    if (typeof ResizeObserver !== "undefined") {
      this._ro = new ResizeObserver((entries) => {
        chatScrollLog("resize-vlist", {
          entries: entries.map((e) => ({
            w: e.contentRect.width,
            h: e.contentRect.height,
          })),
          ...this._scrollMetrics(),
        });
        this._syncHeights();
      });
      this._ro.observe(this.vlist);
    }
    if (!this._scrollBound) {
      this._scrollBound = true;
      this.scrollEl.addEventListener("scroll", () => this._onScroll(), { passive: true });
    }
  }

  reset() {
    this.messages.clear();
    this.ids = [];
    this.heights.clear();
    this.rendered.clear();
    this._prefix = null;
    this._prefixDirty = true;
    this.hasMoreBefore = false;
    this.loadingBefore = false;
    this.maxId = 0;
    if (this.vlist) this.vlist.innerHTML = "";
    this._setPad(this.vpadTop, 0);
    this._setPad(this.vpadBottom, 0);
  }

  rowHeight(id) {
    return this.heights.get(id) ?? EST_ROW_H;
  }

  _gap() {
    return chatMsgGapPx();
  }

  _invalidatePrefix() {
    this._prefixDirty = true;
  }

  _ensurePrefix() {
    if (!this._prefixDirty && this._prefix && this._prefix.length === this.ids.length + 1) {
      return;
    }
    const n = this.ids.length;
    const gap = this._gap();
    if (!this._prefix || this._prefix.length !== n + 1) {
      this._prefix = new Array(n + 1);
    }
    this._prefix[0] = 0;
    for (let i = 0; i < n; i += 1) {
      const step = this.rowHeight(this.ids[i]) + (i > 0 ? gap : 0);
      this._prefix[i + 1] = this._prefix[i] + step;
    }
    this._prefixDirty = false;
  }

  /** Наименьший i (≥ fromIndex), где prefix[i+1] > offset. */
  _firstRowIndexAfterOffset(offset, fromIndex = 0) {
    this._ensurePrefix();
    const n = this.ids.length;
    if (fromIndex >= n) return n;
    let lo = fromIndex;
    let hi = n;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this._prefix[mid + 1] <= offset) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  _cumulativeHeight(endIdxExclusive) {
    if (endIdxExclusive <= 0) return 0;
    this._ensurePrefix();
    return this._prefix[endIdxExclusive];
  }

  _totalContentHeight() {
    return this._cumulativeHeight(this.ids.length);
  }

  _setPad(el, h) {
    if (!el) return;
    el.style.height = `${Math.max(0, Math.round(h))}px`;
  }

  /**
   * @param {object[]} items
   * @param {{ prepend?: boolean, hasMoreBefore?: boolean | null }} opts
   */
  ingest(items, { prepend = false, hasMoreBefore = null } = {}) {
    if (!items.length && !this.ids.length) {
      this.vlist.innerHTML = this.emptyHtml;
      this._setPad(this.vpadTop, 0);
      this._setPad(this.vpadBottom, 0);
      return;
    }
    if (this.vlist.querySelector(".chat-empty")) this.vlist.innerHTML = "";

    const sorted = [...items].sort((a, b) => a.id - b.id);
    for (const m of sorted) {
      this.messages.set(m.id, m);
      this.maxId = Math.max(this.maxId, m.id);
    }

    if (prepend) {
      const existing = new Set(this.ids);
      const newIds = sorted.map((m) => m.id).filter((id) => !existing.has(id));
      this.ids = [...newIds, ...this.ids];
    } else {
      const existing = new Set(this.ids);
      for (const m of sorted) {
        if (!existing.has(m.id)) this.ids.push(m.id);
      }
      this.ids.sort((a, b) => a - b);
    }

    if (hasMoreBefore != null) this.hasMoreBefore = hasMoreBefore;
    this._invalidatePrefix();
    chatScrollLog("ingest", {
      count: sorted.length,
      prepend,
      idsTotal: this.ids.length,
      idRange: this.ids.length ? [this.ids[0], this.ids[this.ids.length - 1]] : null,
      followBottom: this._followBottom,
      ...this._scrollMetrics(),
    });
    this.scheduleVirtualize();
  }

  scheduleVirtualize(reason = "unknown") {
    if (this._virtualRaf) return;
    chatScrollLog("scheduleVirtualize", { reason, ...this._scrollMetrics() });
    this._virtualRaf = requestAnimationFrame(() => {
      this._virtualRaf = null;
      this.virtualize({ _reason: reason });
    });
  }

  _messagesBaseScrollTop() {
    const style = getComputedStyle(this.logEl);
    const padTop = parseFloat(style.paddingTop) || 0;
    return this.logEl.offsetTop + padTop + (this.vpadTop?.offsetHeight || 0);
  }

  isPinnedToBottom(thresholdPx = CHAT_PIN_BOTTOM_PX) {
    const sc = this.scrollEl;
    return sc.scrollHeight - sc.scrollTop - sc.clientHeight <= thresholdPx;
  }

  _fitsInOneWindow() {
    return this.ids.length <= CHAT_VDOM_MAX;
  }

  /** Первая видимая строка и смещение от верха viewport scroll-контейнера. */
  _captureVisibleAnchor() {
    const scRect = this.scrollEl.getBoundingClientRect();
    const rows = this.vlist.querySelectorAll("[data-message-id]");
    for (const row of rows) {
      const rect = row.getBoundingClientRect();
      if (rect.bottom > scRect.top + 2) {
        return {
          messageId: Number(row.dataset.messageId),
          offsetPx: rect.top - scRect.top,
        };
      }
    }
    return null;
  }

  _applyScrollAfterLayout({ followBottom, distanceFromBottom, reason = "virtualize" }) {
    const sc = this.scrollEl;
    const before = sc.scrollTop;
    const beforeH = sc.scrollHeight;
    let targetTop;
    if (followBottom) {
      targetTop = Math.max(0, sc.scrollHeight - sc.clientHeight);
    } else {
      targetTop = Math.max(0, sc.scrollHeight - sc.clientHeight - distanceFromBottom);
    }
    if (Math.abs(sc.scrollTop - targetTop) < 0.5) {
      this._progScrollStreak = 0;
      this._progScrollTotalDelta = 0;
      return;
    }
    this._suppressScroll = true;
    sc.classList.add("chat-scroll--instant");
    sc.scrollTop = targetTop;
    sc.classList.remove("chat-scroll--instant");
    const after = sc.scrollTop;
    const delta = after - before;
    if (Math.abs(delta) > 0.01) {
      this._progScrollStreak += 1;
      this._progScrollTotalDelta += delta;
    } else {
      this._progScrollStreak = 0;
      this._progScrollTotalDelta = 0;
    }
    chatScrollLog("scroll-adjust", {
      reason,
      followBottom,
      distanceFromBottom,
      beforeTop: before,
      afterTop: after,
      deltaTop: delta,
      scrollHeightBefore: beforeH,
      scrollHeightAfter: sc.scrollHeight,
      progScrollStreak: this._progScrollStreak,
      progScrollTotalDelta: this._progScrollTotalDelta,
      progScrollAvgDelta:
        this._progScrollStreak > 0 ? this._progScrollTotalDelta / this._progScrollStreak : 0,
      ...this._scrollMetrics(),
    });
    if (this._progScrollStreak >= 25) {
      chatScrollLog("scroll-adjust-warn streak≥25 (browser may disable scroll anchoring)", {
        streak: this._progScrollStreak,
        totalDelta: this._progScrollTotalDelta,
        avgDelta: this._progScrollTotalDelta / this._progScrollStreak,
      });
    }
    requestAnimationFrame(() => {
      this._suppressScroll = false;
    });
  }

  scrollToBottom({ instant = false, smooth = false } = {}) {
    this.setFollowBottom(true);
    const top = Math.max(0, this.scrollEl.scrollHeight - this.scrollEl.clientHeight);
    if (smooth && typeof this.scrollEl.scrollTo === "function" && !instant) {
      this.scrollEl.scrollTo({ top, behavior: "smooth" });
      return;
    }
    if (this.isPinnedToBottom()) return;
    this._applyScrollAfterLayout({
      followBottom: true,
      distanceFromBottom: 0,
      reason: "scrollToBottom",
    });
  }

  virtualize({ anchorMessageId, anchorOffsetPx, _reason = "virtualize" } = {}) {
    if (!this.ids.length) return;

    const metricsBefore = this._scrollMetrics();
    const followBottom = this._followBottom && anchorMessageId == null;
    const fitsAll = this._fitsInOneWindow();
    const visibleAnchor =
      !followBottom && !fitsAll && anchorMessageId == null && !this._skipScrollMaintain
        ? this._captureVisibleAnchor()
        : null;
    const base = this._messagesBaseScrollTop();
    const viewTop = this.scrollEl.scrollTop - base;
    const viewBottom = viewTop + this.scrollEl.clientHeight;
    const overscanPx = CHAT_VDOM_OVERSCAN_ROWS * EST_ROW_H;

    let start;
    let end;

    if (followBottom) {
      end = this.ids.length;
      start = Math.max(0, end - CHAT_VDOM_MAX);
    } else if (fitsAll) {
      start = 0;
      end = this.ids.length;
    } else {
      const i0 = this._firstRowIndexAfterOffset(viewTop - overscanPx, 0);
      start =
        i0 >= this.ids.length
          ? Math.max(0, this.ids.length - 1)
          : Math.max(0, i0 - CHAT_VDOM_OVERSCAN_ROWS);

      end = this.ids.length;
      const iEnd = this._firstRowIndexAfterOffset(viewBottom + overscanPx, start);
      if (iEnd < this.ids.length) {
        end = Math.min(this.ids.length, iEnd + 1 + CHAT_VDOM_OVERSCAN_ROWS);
      }

      if (end - start > CHAT_VDOM_MAX) {
        end = start + CHAT_VDOM_MAX;
      }
    }

    const want = new Set(this.ids.slice(start, end));
    const removed = [];
    for (const id of [...this.rendered]) {
      if (want.has(id)) continue;
      const el = this.vlist.querySelector(`[data-message-id="${id}"]`);
      if (el) {
        this.heights.set(id, el.offsetHeight);
        this._invalidatePrefix();
        el.remove();
      }
      this.rendered.delete(id);
      removed.push(id);
    }
    if (removed.length && typeof this.onRowsEvicted === "function") {
      this.onRowsEvicted(removed);
    }

    const added = [];
    for (const id of this.ids.slice(start, end)) {
      if (this.rendered.has(id)) continue;
      const m = this.messages.get(id);
      if (!m) continue;
      const wrap = document.createElement("div");
      wrap.innerHTML = this.renderRow(m).trim();
      const el = wrap.firstElementChild;
      if (!el) continue;
      this._insertInOrder(el, id);
      this.rendered.add(id);
      this.heights.set(id, el.offsetHeight || EST_ROW_H);
      this._invalidatePrefix();
      added.push(id);
    }

    const padTopBefore = this.vpadTop?.offsetHeight ?? 0;
    const padBottomBefore = this.vpadBottom?.offsetHeight ?? 0;
    const padTopTarget = this._cumulativeHeight(start);
    const padBottomTarget = Math.max(0, this._totalContentHeight() - this._cumulativeHeight(end));
    this._setPad(this.vpadTop, padTopTarget);
    this._setPad(this.vpadBottom, padBottomTarget);

    chatScrollLog("virtualize-window", {
      reason: _reason,
      followBottom,
      fitsAll,
      visibleAnchor,
      skipScrollMaintain: this._skipScrollMaintain,
      distBottom: metricsBefore.distBottom,
      start,
      end,
      startId: this.ids[start],
      endId: this.ids[end - 1],
      removed,
      added,
      rendered: this.rendered.size,
      ids: this.ids.length,
      viewTop,
      viewBottom,
      base,
      padTopBefore,
      padBottomBefore,
      padTopAfter: this.vpadTop?.offsetHeight,
      padBottomAfter: this.vpadBottom?.offsetHeight,
      padTopTarget,
      padBottomTarget,
      totalContentH: this._totalContentHeight(),
      estVsMeasuredGap: this._totalContentHeight() - this._cumulativeHeight(this.ids.length),
      metricsBefore,
      metricsAfterLayout: null,
    });

    const layoutChanged =
      removed.length > 0 ||
      added.length > 0 ||
      padTopBefore !== padTopTarget ||
      padBottomBefore !== padBottomTarget;

    if (anchorMessageId != null) {
      chatScrollLog("virtualize-anchor", { messageId: anchorMessageId, offsetPx: anchorOffsetPx });
      this.scrollToMessage(anchorMessageId, anchorOffsetPx || 0, { instant: true });
    } else if (this._skipScrollMaintain) {
      /* prepend — scroll восстанавливает preserveScrollOnPrepend */
    } else if (followBottom) {
      if (layoutChanged || metricsBefore.distBottom > 2) {
        this._applyScrollAfterLayout({
          followBottom: true,
          distanceFromBottom: 0,
          reason: _reason,
        });
      }
    } else if (fitsAll) {
      /* все сообщения в DOM — scrollTop не трогаем */
    } else if (visibleAnchor?.messageId && this.containsMessage(visibleAnchor.messageId)) {
      this.scrollToMessage(visibleAnchor.messageId, visibleAnchor.offsetPx, { instant: true });
    }

    chatScrollLog("virtualize-done", {
      reason: _reason,
      ...this._scrollMetrics(),
      renderedCount: this.rendered.size,
    });

    chatDebugLog("virtualize", {
      followBottom,
      fitsAll,
      distBottom: metricsBefore.distBottom,
      start,
      end,
      rendered: this.rendered.size,
      ids: this.ids.length,
      padTop: this.vpadTop?.offsetHeight,
      padBottom: this.vpadBottom?.offsetHeight,
      scrollTop: this.scrollEl.scrollTop,
      scrollHeight: this.scrollEl.scrollHeight,
    });
  }

  _insertInOrder(el, id) {
    const children = this.vlist.querySelectorAll("[data-message-id]");
    for (const ch of children) {
      const cid = Number(ch.dataset.messageId);
      if (cid > id) {
        ch.before(el);
        return;
      }
    }
    this.vlist.append(el);
  }

  _syncHeights() {
    let changed = false;
    this.vlist.querySelectorAll("[data-message-id]").forEach((el) => {
      const id = Number(el.dataset.messageId);
      if (!id) return;
      const h = el.offsetHeight;
      if (this.heights.get(id) !== h) {
        this.heights.set(id, h);
        this._invalidatePrefix();
        changed = true;
      }
    });
    if (changed) {
      chatScrollLog("heights-changed", {
        ...this._scrollMetrics(),
        sample: [...this.heights.entries()].slice(-5),
      });
      this.scheduleVirtualize("heights");
    }
  }

  _onScroll() {
    if (this._suppressScroll) {
      chatScrollLog("scroll-event-suppressed", this._scrollMetrics());
      return;
    }
    chatScrollLog("scroll-event", this._scrollMetrics());
    if (!this._fitsInOneWindow()) {
      this.scheduleVirtualize("scroll");
    }
    if (
      this.scrollEl.scrollTop < CHAT_LOAD_EDGE_PX &&
      this.hasMoreBefore &&
      !this.loadingBefore &&
      typeof this.onNeedOlder === "function"
    ) {
      this.onNeedOlder();
    }
  }

  scrollToMessage(messageId, offsetPx = 0, { instant = false } = {}) {
    const idx = this.ids.indexOf(messageId);
    if (idx < 0) return false;
    // vpadTop уже содержит высоту строк до окна — не считаем её дважды.
    const padTop = this.vpadTop?.offsetHeight || 0;
    const top = this._messagesBaseScrollTop() - padTop + this._cumulativeHeight(idx) - offsetPx;
    const before = this.scrollEl.scrollTop;
    if (instant) this.scrollEl.classList.add("chat-scroll--instant");
    this.scrollEl.scrollTop = Math.max(0, top);
    if (instant) {
      requestAnimationFrame(() => this.scrollEl.classList.remove("chat-scroll--instant"));
    }
    chatScrollLog("scrollToMessage", {
      messageId,
      idx,
      offsetPx,
      beforeTop: before,
      afterTop: this.scrollEl.scrollTop,
      ...this._scrollMetrics(),
    });
    return true;
  }

  /** Сохранить scrollTop при prepend старых сообщений. */
  preserveScrollOnPrepend(fn) {
    const prevHeight = this.scrollEl.scrollHeight;
    const prevTop = this.scrollEl.scrollTop;
    chatScrollLog("prepend-begin", { prevTop, prevHeight, ...this._scrollMetrics() });
    this._skipScrollMaintain = true;
    try {
      fn();
      this.virtualize({ _reason: "prepend" });
    } finally {
      this._skipScrollMaintain = false;
    }
    requestAnimationFrame(() => {
      const nextTop = prevTop + (this.scrollEl.scrollHeight - prevHeight);
      this.scrollEl.scrollTop = nextTop;
      chatScrollLog("prepend-rAF", {
        prevTop,
        prevHeight,
        nextTop,
        scrollHeight: this.scrollEl.scrollHeight,
        ...this._scrollMetrics(),
      });
    });
  }

  captureScrollState(isPinnedBottom) {
    if (isPinnedBottom) {
      return { mode: "bottom", maxId: this.maxId };
    }
    const scRect = this.scrollEl.getBoundingClientRect();
    const rows = this.vlist.querySelectorAll("[data-message-id]");
    for (const row of rows) {
      const rect = row.getBoundingClientRect();
      if (rect.bottom > scRect.top + 4) {
        return {
          mode: "anchor",
          messageId: Number(row.dataset.messageId),
          offsetPx: rect.top - scRect.top,
          maxId: this.maxId,
          oldestId: this.ids[0] ?? 0,
        };
      }
    }
    return { mode: "bottom", maxId: this.maxId };
  }

  containsMessage(id) {
    return this.messages.has(id);
  }

  oldestId() {
    return this.ids[0] ?? 0;
  }
}
