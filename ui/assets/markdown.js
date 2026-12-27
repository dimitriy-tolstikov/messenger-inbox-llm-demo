import DOMPurify from "dompurify";
import { marked } from "marked";

marked.use({
  gfm: true,
  breaks: true,
  hooks: {
    postprocess(html) {
      return html
        .replace(/<table>/g, '<div class="md-table-wrap"><table class="md-table">')
        .replace(/<\/table>/g, "</table></div>");
    },
  },
});

/** GFM thematic break (---, ***, ___); без пустой строки marked трактует --- как setext h2. */
const THEMATIC_BREAK_LINE =
  /^\s{0,3}(?:-(?:\s*-){2,}|\*(?:\s*\*){2,}|_(?:\s*_){2,})\s*$/;

function normalizeThematicBreaks(text) {
  const lines = text.split("\n");
  const out = [];
  for (const line of lines) {
    if (THEMATIC_BREAK_LINE.test(line) && out.length && out[out.length - 1].trim() !== "") {
      out.push("");
    }
    out.push(line);
  }
  return out.join("\n");
}

const PURIFY_OPTS = {
  ADD_ATTR: ["target", "rel", "align"],
};

/** Markdown → безопасный HTML для ленты чата. */
export function renderMarkdown(source) {
  const text = source == null ? "" : String(source);
  if (!text.trim()) {
    return '<p class="md-empty">—</p>';
  }
  const normalized = normalizeThematicBreaks(text);
  const raw = marked.parse(normalized, { async: false });
  const clean = DOMPurify.sanitize(raw, PURIFY_OPTS);
  return clean.replace(/<a /g, '<a target="_blank" rel="noopener noreferrer" ');
}
