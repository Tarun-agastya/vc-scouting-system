/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Language: English / Deutsch (Dec 2026)
   The views are written in English. In German, this translates what the page
   shows as it appears — text between tags, and title / placeholder /
   aria-label / alt — from i18n/de.js (English -> German). A "{name}" in an
   entry stands for a part that changes: "{n} startups" -> "{n} Startups".
   Text with no entry stays English, so a new English string never breaks a
   page; scripts/i18n_strings.py lists what has no German yet.

   Never translated: what people typed or the database holds in a field —
   inputs, textareas, code, .mono and anything inside [data-no-i18n].

   Switching language reloads the page; translating back is never needed.
   ══════════════════════════════════════════════════════════════════════════ */

import DE from "./i18n/de.js";

const KEY = "hubdrive.lang";

function chosen() {
  try {
    const v = localStorage.getItem(KEY);
    if (v === "de" || v === "en") return v;
  } catch { /* private window: fall through */ }
  return /^de\b/i.test(navigator.language || "") ? "de" : "en";
}

export const lang = chosen();
/** For toLocaleString and friends: German dates and 1.234 in German. */
export const locale = lang === "de" ? "de-DE" : "en-GB";
document.documentElement.lang = lang;

export function setLang(next) {
  try { localStorage.setItem(KEY, next); } catch { /* the choice just won't stick */ }
  location.reload();
}

/* ── The list, split once into plain entries and ones with {parts} ──────── */
const exact = new Map();
const patterns = [];
const SLOT = /\{(\w+)\}/;
for (const [en, de] of Object.entries(lang === "de" ? DE : {})) {
  if (!SLOT.test(en)) { exact.set(en, de); continue; }
  const names = [];
  const source = en.split(/(\{\w+\})/).map((part) => {
    const m = /^\{(\w+)\}$/.exec(part);
    if (m) { names.push(m[1]); return "(.*?)"; }
    return part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }).join("");
  const fixed = en.split(/\{\w+\}/);
  patterns.push({ re: new RegExp(`^${source}$`, "s"), names, de,
                  head: fixed[0], tail: fixed[fixed.length - 1], mids: fixed.slice(1, -1).filter(Boolean) });
}
// Longest fixed text first, so "{n} startups in DACH" wins over "{n} startups".
patterns.sort((a, b) => b.re.source.length - a.re.source.length);

/* A pattern that starts or ends with a changing part can match stored prose
   by accident: "{from}–{to} of {total}" matched an AI explanation that had a
   dash and an " of " in it, and turned "city of Munich" into "city von
   Munich". A part at an open end is a count, a date or a name — short. */
const SHORT = (part) => part.length <= 32 && part.trim().split(/\s+/).length <= 3;
function plausible(p, parts, text) {
  // " · " joins two labels side by side; each is looked up on its own.
  if (parts.some((part) => part.includes(" · "))) return false;
  const openStart = !p.head, openEnd = !p.tail;
  if ((openStart || openEnd) && text.length > 200) return false;
  if (openStart && !SHORT(parts[0])) return false;
  if (openEnd && !(p.head.trim().length >= 4 && !openStart) && !SHORT(parts[parts.length - 1])) return false;
  return true;
}

function lookup(text) {
  const hit = exact.get(text);
  if (hit !== undefined) return hit;
  for (const p of patterns) {
    // Cheap checks first: most text on a page is data, not one of these.
    if (!text.startsWith(p.head) || !text.endsWith(p.tail) || !p.mids.every((m) => text.includes(m))) continue;
    const m = p.re.exec(text);
    if (!m || !plausible(p, m.slice(1), text)) continue;
    return p.de.replace(/\{(\w+)\}/g, (all, name) => {
      const i = p.names.indexOf(name);
      if (i < 0) return all;
      const part = m[i + 1];
      return exact.get(part) ?? part;   // "Status: {state}" -> the state word in German too
    });
  }
  return null;
}

/** lookup, then the two shapes most UI lines are built from: labels joined
 *  with " · " ("12 judged · 3 closed for you"), and a label with an arrow or
 *  similar mark after it ("Company ↑"). */
const MARK = /^(.*?[A-Za-z].*?)(\s*[↑↓→↗▾▴…:]+)$/;
function translateKey(key) {
  const hit = lookup(key);
  if (hit !== null) return hit;
  if (key.includes(" · ")) {
    let changed = false;
    const parts = key.split(" · ").map((part) => {
      const de = part ? translateKey(part) : null;
      if (de === null) return part;
      changed = true;
      return de;
    });
    if (changed) return parts.join(" · ");
  }
  const m = MARK.exec(key);
  if (m) {
    const de = lookup(m[1]);
    if (de !== null) return de + m[2];
  }
  return null;
}

/** Translate one message. Lines are looked up one by one when the whole
 *  message isn't in the list, so a confirm() with a list in it still works. */
export function t(message) {
  if (lang === "en" || message == null) return message;
  const text = String(message);
  const whole = translateKey(text.replace(/\s+/g, " ").trim());
  if (whole !== null) return whole;
  if (!text.includes("\n")) return text;
  return text.split(/(\n+)/).map((line) => {
    const key = line.replace(/\s+/g, " ").trim();
    return key ? (translateKey(key) ?? line) : line;
  }).join("");
}

/* ── The page ─────────────────────────────────────────────────────────────── */
const SKIP = "textarea, script, style, code, pre, .mono, [data-no-i18n], [contenteditable=''], [contenteditable='true']";
const ATTRS = ["title", "placeholder", "aria-label", "alt"];
const LETTER = /[A-Za-z]/;

function translateText(node) {
  const data = node.data;
  if (!LETTER.test(data)) return;
  const parent = node.parentElement;
  if (!parent || parent.closest(SKIP)) return;
  const key = data.replace(/\s+/g, " ").trim();
  const de = translateKey(key);
  if (de === null && data.includes("\n")) {
    const lines = t(data);
    if (lines !== data) { node.data = lines; return; }
  }
  if (de === null || de === key) return;
  const lead = /^\s*/.exec(data)[0];
  const trail = /\s*$/.exec(data)[0];
  node.data = lead + de + trail;
}

function translateAttrs(el) {
  for (const name of ATTRS) {
    const v = el.getAttribute(name);
    if (!v || !LETTER.test(v)) continue;
    const de = translateKey(v.replace(/\s+/g, " ").trim());
    if (de !== null && de !== v) el.setAttribute(name, de);
  }
}

function translateTree(root) {
  if (root.nodeType === Node.TEXT_NODE) { translateText(root); return; }
  if (root.nodeType !== Node.ELEMENT_NODE || root.closest(SKIP)) return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) translateText(n);
  translateAttrs(root);
  root.querySelectorAll("[title], [placeholder], [aria-label], [alt]").forEach(translateAttrs);
}

/** Translate the page now and everything added to it later. A no-op in English. */
export function startTranslating(root = document.body) {
  if (lang === "en") return;
  document.title = t(document.title);
  translateTree(root);
  const observer = new MutationObserver((records) => {
    for (const r of records) {
      if (r.type === "childList") r.addedNodes.forEach(translateTree);
      else if (r.type === "characterData") translateText(r.target);
      else if (r.type === "attributes") translateAttrs(r.target);
    }
    observer.takeRecords();   // our own edits above — nothing more to do for them
  });
  observer.observe(root, { childList: true, subtree: true, characterData: true,
                           attributes: true, attributeFilter: ATTRS });
}

/** The DE | EN switch. Put an empty <div class="lang" data-lang-switch> anywhere. */
export function mountLangSwitch() {
  document.querySelectorAll("[data-lang-switch]").forEach((box) => {
    box.setAttribute("role", "group");
    box.setAttribute("aria-label", lang === "de" ? "Sprache" : "Language");
    box.setAttribute("data-no-i18n", "");
    box.innerHTML = "";
    for (const [code, label, name] of [["de", "DE", "Deutsch"], ["en", "EN", "English"]]) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      b.title = name;
      b.setAttribute("aria-pressed", String(code === lang));
      b.addEventListener("click", () => { if (code !== lang) setLang(code); });
      box.appendChild(b);
    }
  });
}
