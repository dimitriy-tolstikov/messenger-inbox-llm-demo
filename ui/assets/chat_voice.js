/** Плеер голосовых в ленте чата (fetch + Bearer, один активный трек). */

/** Подробный лог в консоль. Включить: localStorage inbox_chat_voice_log=1 */
export function chatVoiceLogEnabled() {
  try {
    return localStorage.getItem("inbox_chat_voice_log") === "1";
  } catch {
    return false;
  }
}

let chatVoiceLogSeq = 0;

export function chatVoiceLog(event, detail = {}) {
  if (!chatVoiceLogEnabled()) return;
  chatVoiceLogSeq += 1;
  const payload = { seq: chatVoiceLogSeq, t: performance.now().toFixed(1), ...detail };
  const line = `[chat-voice] ${event}`;
  if (event.includes("error") || event.includes("fail")) {
    console.warn(line, payload);
  } else {
    console.info(line, payload);
  }
}

function formatVoiceTime(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  const s = Math.floor(seconds);
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, "0")}`;
}

const MEDIA_ERR_LABELS = [
  "",
  "MEDIA_ERR_ABORTED",
  "MEDIA_ERR_NETWORK",
  "MEDIA_ERR_DECODE",
  "MEDIA_ERR_SRC_NOT_SUPPORTED",
];

function mediaErrorInfo(audio) {
  const err = audio?.error;
  if (!err) return null;
  return {
    code: err.code,
    label: MEDIA_ERR_LABELS[err.code] || "unknown",
    message: err.message || "",
  };
}

function waitAudioCanPlay(audio, timeoutMs = 20000) {
  if (audio.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) {
    return Promise.resolve();
  }
  return new Promise((resolve, reject) => {
    const timer = window.setTimeout(() => {
      cleanup();
      reject(new Error("audio_load_timeout"));
    }, timeoutMs);
    const onReady = () => {
      cleanup();
      resolve();
    };
    const onFail = () => {
      cleanup();
      const info = mediaErrorInfo(audio);
      reject(new Error(info ? `audio_element_error:${info.label}` : "audio_element_error"));
    };
    const cleanup = () => {
      window.clearTimeout(timer);
      audio.removeEventListener("canplay", onReady);
      audio.removeEventListener("error", onFail);
    };
    audio.addEventListener("canplay", onReady, { once: true });
    audio.addEventListener("error", onFail, { once: true });
    audio.load();
  });
}

export function isVoiceMessage(m) {
  const v = m?.voice;
  return Boolean(v?.available || v?.legacy);
}

export function voiceMessageBodyHtml(m, { escapeHtml, renderMarkdown }) {
  const id = m.id;
  const caption = (m.text || "").trim();
  const available = Boolean(m.voice?.available);
  const legacy = Boolean(m.voice?.legacy);
  const capHtml = caption
    ? `<div class="chat-voice-caption md-content">${renderMarkdown(caption)}</div>`
    : "";
  if (!available && legacy) {
    return `<div class="chat-voice chat-voice--legacy" data-message-id="${id}">
      <div class="chat-voice-bar" aria-hidden="true">
        <span class="chat-voice-icon">🎤</span>
        <span class="chat-voice-waves"></span>
      </div>
      <p class="chat-voice-hint muted">Аудио только в Telegram (сообщение до обновления UI)</p>
      ${capHtml}
    </div>`;
  }
  if (!available) {
    return `<div class="md-content">${escapeHtml(caption || "—")}</div>`;
  }
  return `<div class="chat-voice" data-message-id="${id}" data-voice-ready="0">
    <button type="button" class="chat-voice-play" aria-label="Воспроизвести" data-voice-id="${id}">
      <span class="chat-voice-play-icon" aria-hidden="true">▶</span>
    </button>
    <div class="chat-voice-body">
      <input type="range" class="chat-voice-seek" min="0" max="1000" value="0" step="1"
        aria-label="Позиция воспроизведения" disabled />
      <span class="chat-voice-time" data-voice-time="${id}">0:00</span>
    </div>
    ${capHtml}
  </div>`;
}

export class ChatVoiceController {
  /**
   * @param {() => string} getToken
   * @param {(path: string, opts?: RequestInit) => Promise<Response>} fetchFn
   */
  constructor(getToken, fetchFn, getChannel) {
    this.getToken = getToken;
    this.getChannel = getChannel ?? (() => "");
    const fn = fetchFn ?? fetch;
    // fetch требует Window как this — нельзя вызывать как this.fetchFn(...)
    this.fetchFn = (path, opts) => fn(path, opts);
    /** @type {Map<number, { audio: HTMLAudioElement, url: string, loading?: boolean }>} */
    this.tracks = new Map();
    this.activeId = null;
    this._bound = false;
  }

  bind(root) {
    if (this._bound || !root) return;
    this._bound = true;
    root.addEventListener("click", (ev) => this._onClick(ev));
    root.addEventListener("input", (ev) => this._onSeekInput(ev));
  }

  _rowEl(messageId) {
    return document.querySelector(`.chat-voice[data-message-id="${messageId}"]`);
  }

  _setPlayIcon(messageId, playing) {
    const btn = document.querySelector(`.chat-voice-play[data-voice-id="${messageId}"]`);
    const icon = btn?.querySelector(".chat-voice-play-icon");
    if (icon) icon.textContent = playing ? "⏸" : "▶";
    btn?.setAttribute("aria-label", playing ? "Пауза" : "Воспроизвести");
  }

  _updateProgress(messageId) {
    const track = this.tracks.get(messageId);
    const row = this._rowEl(messageId);
    if (!track || !row) return;
    const { audio } = track;
    const seek = row.querySelector(".chat-voice-seek");
    const timeEl = row.querySelector(`[data-voice-time="${messageId}"]`);
    const dur = audio.duration;
    if (seek && Number.isFinite(dur) && dur > 0) {
      seek.disabled = false;
      seek.value = String(Math.round((audio.currentTime / dur) * 1000));
    }
    if (timeEl) {
      const cur = formatVoiceTime(audio.currentTime);
      const total = Number.isFinite(dur) && dur > 0 ? formatVoiceTime(dur) : "";
      timeEl.textContent = total ? `${cur} / ${total}` : cur;
    }
  }

  async _ensureTrack(messageId) {
    let track = this.tracks.get(messageId);
    if (track) {
      chatVoiceLog("track-cache-hit", { messageId });
      return track;
    }
    const ch = (this.getChannel() || "").trim();
    const q = ch ? `?channel=${encodeURIComponent(ch)}` : "";
    const urlPath = `/api/chat/messages/${messageId}/voice${q}`;
    chatVoiceLog("fetch-start", { messageId, urlPath, hasToken: Boolean(this.getToken()) });
    const token = this.getToken();
    const headers = token ? { Authorization: `Bearer ${token}` } : {};
    let res;
    try {
      res = await this.fetchFn(urlPath, { headers });
    } catch (err) {
      chatVoiceLog("fetch-error", { messageId, name: err?.name, message: err?.message });
      throw err;
    }
    chatVoiceLog("fetch-response", {
      messageId,
      status: res.status,
      ok: res.ok,
      contentType: res.headers.get("content-type"),
      contentLength: res.headers.get("content-length"),
    });
    if (res.status === 401) throw new Error("unauthorized");
    if (!res.ok) {
      const bodySnippet = (await res.text().catch(() => "")).slice(0, 200);
      throw new Error(`voice_http_${res.status}:${bodySnippet}`);
    }
    const rawBlob = await res.blob();
    const mime =
      rawBlob.type ||
      res.headers.get("content-type")?.split(";")[0]?.trim() ||
      "audio/ogg";
    const blob = rawBlob.type ? rawBlob : new Blob([rawBlob], { type: mime });
    chatVoiceLog("blob-ready", { messageId, mime, size: blob.size });
    const objectUrl = URL.createObjectURL(blob);
    const audio = new Audio(objectUrl);
    audio.preload = "auto";
    audio.addEventListener("error", () => {
      chatVoiceLog("audio-error-event", { messageId, ...mediaErrorInfo(audio) });
    });
    track = { audio, url: objectUrl };
    this.tracks.set(messageId, track);
    audio.addEventListener("timeupdate", () => {
      if (this.activeId === messageId) this._updateProgress(messageId);
    });
    audio.addEventListener("loadedmetadata", () => {
      chatVoiceLog("loadedmetadata", { messageId, duration: audio.duration });
      this._updateProgress(messageId);
    });
    audio.addEventListener("ended", () => {
      this._setPlayIcon(messageId, false);
      this.activeId = null;
      audio.currentTime = 0;
      this._updateProgress(messageId);
    });
    await waitAudioCanPlay(audio);
    chatVoiceLog("audio-ready", { messageId, duration: audio.duration, readyState: audio.readyState });
    return track;
  }

  async togglePlay(messageId) {
    const row = this._rowEl(messageId);
    if (!row) return;
    const btn = row.querySelector(".chat-voice-play");
    if (btn) btn.disabled = true;
    try {
      const track = await this._ensureTrack(messageId);
      row.dataset.voiceReady = "1";
      if (this.activeId != null && this.activeId !== messageId) {
        const prev = this.tracks.get(this.activeId);
        if (prev) {
          prev.audio.pause();
          this._setPlayIcon(this.activeId, false);
        }
      }
      if (this.activeId === messageId && !track.audio.paused) {
        track.audio.pause();
        this._setPlayIcon(messageId, false);
        this.activeId = null;
        return;
      }
      await track.audio.play();
      this.activeId = messageId;
      this._setPlayIcon(messageId, true);
      this._updateProgress(messageId);
      chatVoiceLog("play-started", { messageId });
    } catch (err) {
      chatVoiceLog("play-failed", {
        messageId,
        name: err?.name,
        message: err?.message,
        mediaError: mediaErrorInfo(this.tracks.get(messageId)?.audio),
      });
      console.error("[chat-voice] воспроизведение не удалось", messageId, err);
      const hint = row.querySelector(".chat-voice-load-err");
      if (!hint) {
        const p = document.createElement("p");
        p.className = "chat-voice-load-err error";
        p.textContent = "Не удалось загрузить аудио";
        if (chatVoiceLogEnabled() && err?.message) {
          const span = document.createElement("span");
          span.className = "muted";
          span.textContent = ` (${err.message})`;
          p.appendChild(span);
        }
        row.appendChild(p);
      }
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  _onClick(ev) {
    const btn = ev.target.closest(".chat-voice-play");
    if (!btn) return;
    const id = Number(btn.dataset.voiceId);
    if (!id) return;
    ev.preventDefault();
    this.togglePlay(id).catch(() => {});
  }

  _onSeekInput(ev) {
    const seek = ev.target;
    if (!seek.classList.contains("chat-voice-seek")) return;
    const row = seek.closest(".chat-voice");
    const id = Number(row?.dataset.messageId);
    const track = this.tracks.get(id);
    if (!track || !Number.isFinite(track.audio.duration)) return;
    const ratio = Number(seek.value) / 1000;
    track.audio.currentTime = ratio * track.audio.duration;
    this._updateProgress(id);
  }

  /** Освободить blob/audio для сообщений, ушедших из DOM (виртуализация). */
  evictTracks(messageIds) {
    for (const rawId of messageIds) {
      const messageId = Number(rawId);
      if (!messageId) continue;
      const track = this.tracks.get(messageId);
      if (!track) continue;
      if (this.activeId === messageId) {
        track.audio.pause();
        this._setPlayIcon(messageId, false);
        this.activeId = null;
      }
      track.audio.removeAttribute("src");
      track.audio.load();
      URL.revokeObjectURL(track.url);
      this.tracks.delete(messageId);
      chatVoiceLog("track-evicted", { messageId });
    }
  }
}
