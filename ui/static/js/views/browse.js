/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Browse & Search
   Keyword + semantic search, filters, sortable table, and an inline detail
   panel (profile, provenance timeline, score breakdown, edit, delete).
   Preserves every Streamlit Browse capability, plus semantic search toggle
   and CSV export.
   ══════════════════════════════════════════════════════════════════════════ */

import { api, fmt, esc } from "../api.js";
import { toast, confirmAction, askReason, navigate, recordBatch } from "../router.js";
import { wireSelection, clearOnEscape } from "../selection.js";
import { t } from "../i18n.js";

/* The column catalogue (Phase 1, 23 Sep 2026).
   Every column the list endpoint can fill, with the ones shown by default
   flagged. Name is not listed because it is always first and never optional —
   a row you cannot identify is not a row.

   `sortable` is true only where the BACKEND can order by that key. Marking a
   column sortable that the API does not understand puts an arrow on the header
   and silently sorts by date, which is exactly the bug fixed earlier today. */
const ALL_COLUMNS = [
  ["short_description", "What they do", false, false],
  ["city",              "Location",     true,  true],
  ["founded_year",      "Founded",      true,  true],
  ["industry",          "Industry",     true,  true],
  ["sub_industry",      "Sub-industry", true,  false],
  ["tech_cluster",      "Cluster",      true,  false],
  ["enrichment_score",  "Score",        true,  true],
  ["verification_status", "State",      true,  true],
  ["interest_status",   "Interest",     true,  false],
  ["funding_stage",     "Stage",        true,  false],
  ["employee_count",    "Employees",    true,  false],
  ["business_model",    "Model",        true,  false],
  ["total_funding_usd", "Funding",      false, false],
  ["tags",              "Tags",         false, false],
  ["website",           "Website",      false, false],
  ["source_url",        "Source",       false, false],
];

const COLUMN_STORAGE_KEY = "browse.columns.v1";

function defaultColumnKeys() {
  return ALL_COLUMNS.filter(([, , , on]) => on).map(([k]) => k);
}

function loadColumnKeys() {
  try {
    const saved = JSON.parse(localStorage.getItem(COLUMN_STORAGE_KEY) || "null");
    if (!Array.isArray(saved) || !saved.length) return defaultColumnKeys();
    // Drop anything no longer in the catalogue, so removing a column in code
    // cannot leave a saved preference rendering a blank stripe forever.
    const known = new Set(ALL_COLUMNS.map(([k]) => k));
    const kept = saved.filter((k) => known.has(k));
    // 22 Dec 2026: the founding year is the key field — shown once to people
    // who saved their columns before; they can still switch it off.
    if (kept.length && !localStorage.getItem("browse.columns.founded")) {
      localStorage.setItem("browse.columns.founded", "1");
      if (!kept.includes("founded_year")) { kept.push("founded_year"); saveColumnKeys(kept); }
    }
    return kept.length ? kept : defaultColumnKeys();
  } catch { return defaultColumnKeys(); }
}

function saveColumnKeys(keys) {
  try { localStorage.setItem(COLUMN_STORAGE_KEY, JSON.stringify(keys)); } catch { /* private mode */ }
}

/* One renderer per column. Keeping them here rather than inline in the row
   template is what makes the set configurable at all — the row builds itself
   from whichever keys are active. */
const CELL = {
  short_description: (s) => `<span class="dim">${esc(s.short_description, "—")}</span>`,
  city:              (s) => `<span class="dim">${esc([s.city, s.country].filter(Boolean).join(", "), "—")}</span>`,
  industry:          (s) => `<span class="dim">${esc(s.industry, "—")}</span>`,
  sub_industry:      (s) => `<span class="dim">${esc(s.sub_industry, "—")}</span>`,
  tech_cluster:      (s) => `<span class="dim">${esc(s.tech_cluster, "—")}</span>`,
  enrichment_score:  (s) => `<span class="mono score-n">${s.enrichment_score ?? "—"}</span>${s.score_tier ? ` <span class="chip ${tierChipClass(s.score_tier)}">${esc(s.score_tier.replace(/_/g, " ").toLowerCase())}</span>` : ""}`,
  verification_status: (s) => verificationBadge(s.verification_status),
  interest_status:   (s) => s.interest_status ? interestBadge(s.interest_status) : `<span class="dim">—</span>`,
  funding_stage:     (s) => `<span class="dim">${esc(s.funding_stage, "—")}</span>`,
  employee_count:    (s) => `<span class="dim">${esc(s.employee_count, "—")}</span>`,
  founded_year:      (s) => foundedCell(s),
  business_model:    (s) => `<span class="dim">${esc(s.business_model, "—")}${s.is_gmbh ? " · GmbH" : ""}</span>`,
  // fmt has no money helper, and adding one for a single column is more
  // surface than it earns. Compact and local to the renderer.
  total_funding_usd: (s) => {
    const v = s.total_funding_usd;
    if (!v) return `<span class="dim">—</span>`;
    const m = v >= 1e9 ? `${(v / 1e9).toFixed(1)}B` : v >= 1e6 ? `${(v / 1e6).toFixed(1)}M`
            : v >= 1e3 ? `${(v / 1e3).toFixed(0)}k` : String(v);
    return `<span class="mono dim">$${m}</span>`;
  },
  tags:              (s) => (s.tags || []).length ? (s.tags || []).slice(0, 3).map((t) => `<span class="chip">${esc(t)}</span>`).join(" ") : `<span class="dim">—</span>`,
  website:           (s) => s.website ? `<a href="${esc(s.website)}" target="_blank" rel="noopener" onclick="event.stopPropagation()">${esc(s.website.replace(/^https?:\/\/(www\.)?/, ""))}</a>` : `<span class="dim">—</span>`,
  source_url:        (s) => s.source_url
    ? `<a href="${esc(s.source_url)}" target="_blank" rel="noopener" title="${esc(s.source_url)}" onclick="event.stopPropagation()">${esc(sourceLabel(s.source_url, s.source))}</a>`
    : `<span class="dim">${esc(sourceLabel(s.source_url, s.source))}</span>`,
};

/* Phase V-3: only shown while a thesis is selected — relevance sort takes
   over from the normal `sort`/`order` columns, so it's not clickable-sortable
   like the rest (the backend already returns it pre-ranked). */
const RELEVANCE_COLUMN = ["relevance_score", "Relevant to", false];

/** "https://www.munich-startup.de/en/x" -> "munich-startup.de" (falls back to the coarse source type). */
/* One-liner on hover (23 Sep 2026).
   Rows are single-height so the eye can run down the column without the
   rhythm breaking; what a company does lives in a tooltip instead.

   The tooltip is ONE element on <body>, moved on hover, not one per row.
   .table-wrap sets overflow-x:auto, which makes overflow-y compute to auto
   too — a tooltip positioned inside it would be clipped exactly at the row
   edge where it needs to appear. pointer-events:none so it can never swallow
   the row click that opens the detail panel. */
let _rowTip = null;

function attachRowTooltip(wrap) {
  if (!_rowTip) {
    _rowTip = document.createElement("div");
    _rowTip.className = "row-tip";
    document.body.appendChild(_rowTip);
  }
  const hide = () => _rowTip.classList.remove("is-on");

  wrap.querySelectorAll("tbody tr[data-tip]").forEach((tr) => {
    const text = tr.dataset.tip;
    if (!text) return;
    tr.addEventListener("mouseenter", () => {
      _rowTip.textContent = text;
      _rowTip.classList.add("is-on");
      const r = tr.getBoundingClientRect();
      // Measure after showing, so a long one-liner flips above the row
      // instead of running off the bottom of the window.
      const h = _rowTip.offsetHeight;
      const below = r.bottom + 6;
      _rowTip.style.top = (below + h > window.innerHeight ? r.top - h - 6 : below) + "px";
      _rowTip.style.left = Math.min(r.left + 34, window.innerWidth - _rowTip.offsetWidth - 14) + "px";
    });
    tr.addEventListener("mouseleave", hide);
  });
  wrap.addEventListener("scroll", hide, { passive: true });
}

/* The change timeline (Phase 2).
   Fetched separately from the record itself: it is the one part of the panel
   that can be slow on a much-recrawled company, and nobody should wait on it
   to read the profile. An empty history is stated plainly rather than hidden,
   because "nothing has changed" and "we weren't recording yet" look identical
   in an empty list and mean different things. */
/* ── "Verify now" runs in the worker ─────────────────────────────────────────
   POST /scout/startup/{id}/web-verify only queues the check. This module
   stays loaded while the person moves between pages, so the watch below
   keeps polling and says when a check is done, wherever they are — leaving
   Browse no longer loses it (24 Nov 2026). */
const _webChecks = new Map();   // startup id -> name
let _webCheckTimer = null;

const isRunning = (job) => job && (job.status === "queued" || job.status === "running");

/** Did the finished job write this result, or is the result older? */
function freshResult(st) {
  const r = st.result, job = st.job;
  if (!r) return null;
  if (!job || !job.started_at || !r.checked_at) return r;
  return new Date(r.checked_at) >= new Date(job.started_at) ? r : null;
}

function webCheckLine(name, st) {
  const job = st.job, r = freshResult(st);
  if (job?.status === "failed") return `${name}: the web check failed — ${job.error || "see the Ingestion page"}`;
  if (job?.status === "cancelled") return `${name}: the web check was stopped`;
  if (!r) {
    return (job?.result?.errors || 0) > 0
      ? `${name}: the web check couldn't finish (the AI was unavailable) — try again later`
      : `${name}: the web search found nothing about this company`;
  }
  if (r.identity_match === false) return `${name}: the web check couldn't confirm this is the right company`;
  const filled = Object.keys(r.filled || {}), waiting = Object.keys(r.waiting || {});
  const parts = [];
  if (filled.length) parts.push(`filled ${filled.map((f) => f.replace(/_/g, " ")).join(", ")}`);
  if (waiting.length) parts.push(`${waiting.length} change${waiting.length === 1 ? "" : "s"} waiting in the Review Inbox`);
  return `${name}: web check done — ${parts.length ? parts.join("; ") : "nothing new"}`;
}

function watchWebCheck(id, name) {
  _webChecks.set(id, name);
  if (_webCheckTimer) return;
  _webCheckTimer = setInterval(async () => {
    for (const [sid, sname] of [..._webChecks]) {
      let st;
      try { st = await api.webVerifyStatus(sid); } catch { continue; }
      if (isRunning(st.job)) continue;
      _webChecks.delete(sid);
      toast(webCheckLine(sname, st), st.job?.status === "failed" ? "error" : "ok",
            () => navigate(`#/browse?q=${encodeURIComponent(sname)}`));
      document.dispatchEvent(new CustomEvent("webcheck:done", { detail: { id: sid, status: st } }));
    }
    if (!_webChecks.size) { clearInterval(_webCheckTimer); _webCheckTimer = null; }
  }, 5000);
}

const CHANGE_SOURCE_LABEL = {
  crawl: "crawl", newsletter: "newsletter", rss: "RSS", review: "approved review",
  merge: "merge", undo: "undo", manual: "manual edit", web_verify: "web check",
  system: "unattributed",
};

const UC_STAGE = { found: "Found", shortlisted: "Shortlisted", contacted: "Contacted", replied: "Replied",
                   meeting: "Meeting", presented: "Presented to partner", won: "Won", declined: "Declined" };
const NEWS_KIND = { funding: "Funding", insolvency: "Insolvency", news: "News" };

/** The drawer's "Use cases & contact" card (Ask HubDrive U3-U5). */
async function loadUseCases(cell, id) {
  const box = cell.querySelector("#usecases-body");
  if (!box) return;
  let x;
  try { x = await api.startupUseCases(id); }
  catch { box.innerHTML = `<div class="dim" style="font-size:12px">Couldn't load.</div>`; return; }
  const c = x.contact || {};
  const contact = c.email
    ? `<span class="board__mail">${esc(c.email)}</span>
       ${c.source_url ? `<a class="dim" href="${esc(c.source_url)}" target="_blank" rel="noopener">source page ↗</a>` : c.status === "manual" ? `<span class="dim">typed in by hand</span>` : ""}
       <button class="btn btn--ghost btn--xs" id="uc-contact-remove">Remove</button>`
    : c.status === "none" ? `<strong>None published</strong> <span class="dim">— never guessed</span>`
    : c.status === "removed" ? `<span class="dim">Removed — HubDrive won't look it up again</span>`
    : `<span class="dim">Not looked up</span>`;
  const w = x.website || {};
  const site = w.status === "dead" ? `<span class="chip chip--danger chip--xs">Website gone (2 weekly checks failed)</span>`
    : w.failed_once ? `<span class="chip chip--warning chip--xs">Website failed last check</span>`
    : w.status === "redirect" ? `<span class="chip chip--xs">Website now redirects elsewhere</span>`
    : w.status === "ok" ? `<span class="dim">Website up (checked ${fmt.dateTime(w.checked_at)})</span>` : "";
  box.innerHTML = `
    <div class="stack" style="gap:10px;font-size:13px">
      ${x.use_cases.length ? x.use_cases.map((u) => `
        <a class="row" href="#/ask?id=${u.use_case_id}&tab=board" style="gap:8px;color:inherit;text-decoration:none">
          <span class="chip chip--xs">${esc(UC_STAGE[u.stage] || u.stage)}</span>
          <span class="grow">${u.partner ? `<strong>${esc(u.partner)}</strong> · ` : ""}${esc(u.title || "")}
            <span class="dim">— ${esc(u.need || "")}</span></span>
          ${u.pinned ? `<span class="chip chip--brand chip--xs">Top 3</span>` : ""}
        </a>`).join("") : `<div class="dim" style="font-size:12px">Not in any use case yet.</div>`}
      <div class="row wrap" style="gap:8px;align-items:baseline"><span class="dt-label">Contact</span> ${contact}
        ${!c.email ? `<button class="btn btn--ghost btn--xs" id="uc-contact-add">Add by hand</button>` : ""}</div>
      ${site ? `<div class="row wrap" style="gap:8px;align-items:baseline"><span class="dt-label">Website</span> ${site}</div>` : ""}
      ${x.news.length ? `<div class="stack" style="gap:4px"><span class="dt-label">News</span>
        ${x.news.map((n) => `<a class="ask__site" href="${esc(n.url)}" target="_blank" rel="noopener">${NEWS_KIND[n.kind] || "News"} · ${esc(n.title)}</a>`).join("")}</div>` : ""}
    </div>`;
  box.querySelector("#uc-contact-remove")?.addEventListener("click", async () => {
    const reason = await askReason("The contact email is removed, and HubDrive won't look it up again.",
      { title: "Remove the email — why?", action: "Remove", suggestions: ["The startup asked us to", "Wrong address", "Person left the company"] });
    if (!reason) return;
    try { await api.removeContact(id, reason); toast("Removed"); loadUseCases(cell, id); } catch (err) { toast(err.message, "error"); }
  });
  box.querySelector("#uc-contact-add")?.addEventListener("click", async () => {
    const email = window.prompt(t("The startup's general contact email (e.g. info@…):"));
    if (!email) return;
    try { await api.setContact(id, email); toast("Saved"); loadUseCases(cell, id); } catch (err) { toast(err.message, "error"); }
  });
}

async function loadHistory(cell, id) {
  const body = cell.querySelector("#history-body");
  if (!body) return;
  let rows;
  try { rows = (await api.startupHistory(id, 60)).history; }
  catch (err) { body.innerHTML = `<div class="dim" style="font-size:12px">Couldn't load history (${esc(err.message)})</div>`; return; }

  if (!rows.length) {
    body.innerHTML = `<div class="dim" style="font-size:12px">
      No changes recorded. Field history started on 23 Sep 2026 — anything before that
      wasn't kept, so an older record shows nothing here until it next changes.</div>`;
    return;
  }

  body.innerHTML = `<div class="stack" style="gap:9px">
    ${rows.map((h) => `
      <div style="font-size:12px;border-left:2px solid var(--border);padding-left:9px">
        <div class="row" style="gap:6px;align-items:baseline">
          <strong style="font-size:11.5px">${esc(h.field.replace(/_/g, " "))}</strong>
          <span class="dim" style="font-size:11px">${esc(CHANGE_SOURCE_LABEL[h.source] || h.source)}</span>
          <span style="font-size:11px">· ${esc(h.changed_by || "HubDrive (automatic)")}</span>
          <span class="grow"></span>
          <span class="dim" style="font-size:11px">${fmt.dateTime(h.changed_at)}</span>
        </div>
        <div style="margin-top:2px;line-height:1.5">
          ${h.old ? `<span class="dim" style="text-decoration:line-through">${esc(h.old)}</span> ` : `<span class="dim">(empty)</span> `}
          <span style="color:var(--text-dim)">→</span>
          ${h.new ? ` ${esc(h.new)}` : ` <span class="dim">(cleared)</span>`}
        </div>
        ${h.detail ? `<div class="dim truncate" style="font-size:10.5px;margin-top:2px">${esc(h.detail)}</div>` : ""}
      </div>`).join("")}
  </div>`;
}

function sourceLabel(sourceUrl, source) {
  if (sourceUrl) {
    try {
      const host = new URL(sourceUrl).hostname;
      return host.startsWith("www.") ? host.slice(4) : host;
    } catch { /* not a valid URL */ }
  }
  return source || "—";
}

/* Phase H-3: trust-state badge — unverified (neutral) / verified (lime) /
   flagged (red), so a wrong-data record is visible right in the table,
   not just in the detail drawer. */
/* The founding year with how sure HubDrive is of it (processing/founding_year.py). */
const FOUNDED_STATE = {
  proven:    ["✓", "Proven: stated by the company, a register, or two sites that agree"],
  manual:    ["✓", "Entered by a person"],
  likely:    ["?", "Likely: only one source, or sources one year apart"],
  conflict:  ["⚠", "Sources disagree: please check"],
  not_found: ["", "Looked for, not found yet"],
};
function foundedCell(s) {
  const [mark, why] = FOUNDED_STATE[s.founded_year_status]
    || (s.founded_year ? ["?", "Not checked yet"] : ["", "Not looked for yet"]);
  const year = s.founded_year ? esc(s.founded_year) : (s.founded_year_status === "conflict" ? "" : "—");
  return `<span class="${mark === "⚠" ? "" : "dim"}" title="${why}">${year} ${mark}</span>`;
}
function foundedProof(s) {
  const url = /^https?:\/\//i.test(s.founded_year_source_url || "") ? s.founded_year_source_url : "";
  const seen = Object.entries(s.founded_year_evidence?.seen || {});
  const others = s.founded_year_status === "conflict"
    ? seen.map(([y, sites]) => `${y} (${sites.join(", ")})`).join(" · ") : "";
  return `${foundedCell(s)}${url ? ` <a href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="${esc(s.founded_year_evidence?.quote || "")}">source</a>` : ""}${others ? `<div class="dim" style="font-size:12px">${esc(others)}</div>` : ""}`;
}

function verificationBadge(status) {
  const s = status || "unverified";
  const cls = s === "verified" ? "chip--brand" : s === "flagged" ? "chip--danger" : "";
  const label = s === "verified" ? "✓ verified" : s === "flagged" ? "🚩 flagged" : "⚠ unverified";
  return `<span class="chip ${cls}">${label}</span>`;
}

/* Phase Q3: manual Interested/Not Interested badge — distinct from the
   verification badge (that's about data trust; this is a human's business
   judgment). Unset renders as a dim dash, never hidden. */
function interestBadge(status) {
  if (status === "interested") return `<span class="chip chip--brand">👍 interested</span>`;
  if (status === "not_interested") return `<span class="chip">👎 not interested</span>`;
  return `<span class="dim">—</span>`;
}

const EDITABLE_FIELDS = [
  ["name", "Name", "text"], ["website", "Website", "text"],
  ["short_description", "One-liner", "text"], ["description", "Description", "textarea"],
  ["industry", "Industry", "text"], ["tech_cluster", "Tech cluster", "text"],
  ["funding_stage", "Funding stage", "text"], ["city", "City", "text"],
  ["country", "Country", "text"], ["address", "Address", "text"],
  ["employee_count", "Employees", "text"], ["founded_year", "Founded year", "number"],
  ["contact_info", "Contact", "text"], ["linkedin", "LinkedIn", "text"],
];

/* How a search row matched (startup_search.py) — only the two that need
   saying: a corrected typo, and a match by meaning rather than by words. */
const MATCH_CHIP = {
  fuzzy: ` <span class="chip" style="font-size:10.5px" title="Close spelling of what you typed">≈ spelling</span>`,
  related: ` <span class="chip" style="font-size:10.5px" title="Doesn't contain your words but is close in meaning">similar topic</span>`,
};

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

function tierChipClass(tier) {
  if (tier === "PRIORITY" || tier === "HIGH_QUALITY_LEAD") return "chip--brand";
  if (tier === "WEAK_SIGNAL") return "";
  return "";
}

function csvEscape(v) {
  const s = v === null || v === undefined ? "" : String(v);
  return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
}

function downloadCsv(rows) {
  if (!rows.length) { toast("Nothing to export", "error"); return; }
  const cols = ["name", "industry", "tech_cluster", "country", "city", "funding_stage",
                "employee_count", "score_tier", "enrichment_score", "source", "source_url", "verification_status"];
  const lines = [cols.join(",")];
  for (const r of rows) lines.push(cols.map((c) => csvEscape(r[c])).join(","));
  const blob = new Blob([lines.join("\n")], { type: "text/csv" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `scout-startups-${new Date().toISOString().slice(0, 10)}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}

export default {
  title: "Browse & Search",

  mount(el, params = {}) {
    const state = {
      mode: "keyword",           // "keyword" | "semantic"
      columns: loadColumnKeys(),  // Phase 1: which columns are shown, per browser
      q: params.q || "",          // #/browse?q=… — the ⌘K palette opens a search here
      filters: { industry: "", place: "", city: "", tech_cluster: "", funding_stage: "", score_tier: "", employee_count: "", verification_status: "", source_url: "", interest_status: "", business_model: "", is_gmbh: "", founded: "" },
      thesis: "",           // Phase V-3: selected thesis id — "" means normal sort/order browsing
      priorityFirst: false, // Phase P-1: sort=priority — startups matching a priority thesis (e.g. SÜDPACK) first
      sort: "name", order: "asc",
      // 27 Oct 2026: with a search typed, rows come best match first unless
      // someone has clicked a column header since (then that column wins).
      userSorted: false,
      loadSeq: 0,          // a slower, older response must never replace a newer one
      limit: 50, offset: 0,
      expandedId: null,
      lastRows: [], lastTotal: 0,
      aiAnalysis: null,
      countries: null,     // {dach, none, countries: [{name, count}]} — fetched once, for the country filter
      sourceSites: null,   // [{label, count}] — fetched once, populates the source-website filter
      theses: null,        // [{id, name, kind, summary}] — fetched once, populates the "Relevant to" dropdown
      // Deduplicate panel. `scope` is "all" or "selected"; `plan` is the last
      // dry-run for exactly the current scope+options (cleared when either
      // changes, so a stale preview can never be applied).
      dedup: { open: false, scope: "all", includeReview: true, plan: null, busy: false, result: null },
      selectedIds: new Set(), // Phase Q2/Q3: row-checkbox selection, shared by bulk verify/recheck + bulk interest marking
    };

    el.innerHTML = `
      <div class="stack">
        <div class="card" id="search-card"></div>
        <div id="dedup-panel"></div>
        <div id="selection-toolbar"></div>
        <div id="results-region"></div>
      </div>`;

    const searchCard = el.querySelector("#search-card");
    const dedupPanel = el.querySelector("#dedup-panel");
    const selectionToolbar = el.querySelector("#selection-toolbar");
    const resultsRegion = el.querySelector("#results-region");

    /* Phase Q2/Q3: shared bulk-action toolbar — appears only when ≥1 row is
       selected. Q3's mark-interest buttons are wired here now; Q2's bulk
       verify/recheck buttons slot into the same toolbar. */
    function renderSelectionToolbar() {
      const n = state.selectedIds.size;
      // The Deduplicate panel shows "Only the N selected", and a preview made
      // for a different selection must never be the one that gets applied.
      if (state.dedup.open) {
        if (state.dedup.scope === "selected") { state.dedup.plan = null; state.dedup.result = null; }
        if (!state.dedup.busy) renderDedupPanel();
      }
      if (!n) { selectionToolbar.innerHTML = ""; return; }
      selectionToolbar.innerHTML = `
        <div class="card row wrap" style="gap:10px;align-items:center;background:var(--surface-2)">
          <strong style="font-size:13px">${n} selected</strong>
          <button class="btn btn--sm" id="sel-mark-interested">👍 Mark Interested</button>
          <button class="btn btn--sm" id="sel-mark-not-interested">👎 Mark Not Interested</button>
          <button class="btn btn--ghost btn--sm" id="sel-clear-interest" title="Clear interest marking back to unset">— Clear marking</button>
          <span style="width:1px;height:20px;background:var(--border)"></span>
          <button class="btn btn--sm" id="sel-recheck" title="Re-run the deterministic + AI verification pass on exactly these startups, even if already verified">🔁 Recheck selected</button>
          <button class="btn btn--sm" id="sel-web-verify" title="Search the live web to verify/correct these startups — results stage in the Review Inbox, tagged to this batch">🌐 Web-verify selected</button>
          <span style="width:1px;height:20px;background:var(--border)"></span>
          <button class="btn btn--sm" id="sel-delete" title="Delete the selected startups — they go to the Trash for 30 days, restorable">🗑 Delete selected</button>
          <button class="btn btn--sm" id="sel-delete-block" title="Delete them AND never add them again — for entries that are not startups (incubators, associations, large companies…)">🚫 Not startups — delete &amp; block</button>
          <span style="width:1px;height:20px;background:var(--border)"></span>
          <button class="btn btn--sm" id="sel-export" title="Download just the selected rows as CSV">⬇ Export selected</button>
          <span class="grow"></span>
          <button class="btn btn--ghost btn--sm" id="sel-clear">Clear selection (Esc)</button>
        </div>`;

      const markInterest = async (status) => {
        const ids = [...state.selectedIds];
        try {
          const res = await api.markInterest(ids, status);
          toast(`Marked ${res.updated} startup${res.updated === 1 ? "" : "s"}`);
          state.selectedIds.clear();
          load();
        } catch (err) {
          toast(`Mark failed: ${err.message}`, "error");
        }
      };
      selectionToolbar.querySelector("#sel-mark-interested").addEventListener("click", () => markInterest("interested"));
      selectionToolbar.querySelector("#sel-mark-not-interested").addEventListener("click", () => markInterest("not_interested"));
      selectionToolbar.querySelector("#sel-clear-interest").addEventListener("click", () => markInterest(null));
      selectionToolbar.querySelector("#sel-recheck").addEventListener("click", () => runSelectedVerification("recheck"));
      selectionToolbar.querySelector("#sel-web-verify").addEventListener("click", () => runSelectedVerification("web-verify"));
      const deleteSelected = async (block) => {
        const ids = [...state.selectedIds];
        const names = ids.slice(0, 6).map((id) => state.lastRows.find((r) => r.id === id)?.name).filter(Boolean);
        const list = names.length ? `\n\n${names.join(", ")}${ids.length > names.length ? ` … and ${ids.length - names.length} more` : ""}` : "";
        const reason = await askReason(block
          ? `Delete ${ids.length} startup${ids.length === 1 ? "" : "s"} AND never add ${ids.length === 1 ? "it" : "them"} again?${list}\n\nUse this for entries that are not startups. Restoring from the Trash lifts the block too.`
          : `Delete ${ids.length} startup${ids.length === 1 ? "" : "s"}?${list}\n\nThey can come back if a source lists them again.`,
          block ? { suggestions: ["Not a startup", "An investor or fund", "An event or programme", "A person, not a company", "A city or a topic"] } : undefined);
        if (!reason) return;
        try {
          const res = await api.bulkDeleteStartups(ids, block, reason);
          const n = res.deleted.length;
          toast(`Deleted ${n} startup${n === 1 ? "" : "s"}${block ? " — blocked from being added again" : ""}` +
                `${res.failed.length ? `; ${res.failed.length} failed` : ""}`, res.failed.length ? "error" : undefined);
          state.selectedIds.clear();
          load();
        } catch (err) {
          toast(`Delete failed: ${err.message}`, "error");
        }
      };
      selectionToolbar.querySelector("#sel-delete").addEventListener("click", () => deleteSelected(false));
      selectionToolbar.querySelector("#sel-delete-block").addEventListener("click", () => deleteSelected(true));
      selectionToolbar.querySelector("#sel-export").addEventListener("click", () =>
        downloadCsv(state.lastRows.filter((r) => state.selectedIds.has(r.id))));
      selectionToolbar.querySelector("#sel-clear").addEventListener("click", () => {
        state.selectedIds.clear();
        renderResults();
      });
    }

    /* ── Deduplicate ──────────────────────────────────────────────────────
       Two steps, never one: Preview (a dry run — writes nothing) and then
       Merge, which acts on that same plan. Merging deletes records, so the
       counts and the actual pairs are on screen before the button that does
       it exists. Every merge is snapshotted and undoable from the Review
       Inbox → Recent merges, and a fresh backup is taken automatically. */
    function dedupIds() {
      return state.dedup.scope === "selected" ? [...state.selectedIds] : null;
    }

    function renderDedupPanel() {
      const d = state.dedup;
      if (!d.open) { dedupPanel.innerHTML = ""; return; }
      const nSel = state.selectedIds.size;
      if (d.scope === "selected" && !nSel) d.scope = "all";
      const p = d.plan;
      const heldTotal = p ? Object.values(p.held || {}).reduce((a, b) => a + b, 0) : 0;

      const pairRows = (p && p.merge_preview || []).map((m) =>
        `<div class="row" style="gap:8px;font-size:12.5px"><span>${esc(m.loser)} → <strong>${esc(m.keeper)}</strong></span>
           <span class="dim">${esc(m.rule)}</span></div>`).join("");

      dedupPanel.innerHTML = `
        <div class="card" style="border-left:3px solid var(--accent-ink)">
          <div class="card__head"><span class="card__title">🔗 Deduplicate</span>
            <button class="btn btn--ghost btn--sm" id="dd-close" style="margin-left:auto">✕</button></div>
          <div class="stack" style="gap:10px">
            <div class="row wrap" style="gap:18px">
              <label class="row" style="gap:6px;cursor:pointer">
                <input type="radio" name="dd-scope" value="all" ${d.scope === "all" ? "checked" : ""}>
                <span><strong>All records</strong> <span class="dim">— scan the whole database</span></span></label>
              <label class="row" style="gap:6px;cursor:${nSel ? "pointer" : "not-allowed"};${nSel ? "" : "opacity:.5"}">
                <input type="radio" name="dd-scope" value="selected" ${d.scope === "selected" ? "checked" : ""} ${nSel ? "" : "disabled"}>
                <span><strong>Only the ${nSel} selected</strong>
                  <span class="dim">— ${nSel ? "duplicates of those records, wherever the other copy is" : "tick rows in the table first"}</span></span></label>
            </div>
            <label class="row" style="gap:6px;cursor:pointer;font-size:12.5px">
              <input type="checkbox" id="dd-review" ${d.includeReview ? "checked" : ""}>
              <span>Send the unclear ones to <strong>Review Inbox → 🔗 Duplicates</strong>
                <span class="dim">(same name but two websites or cities, near-names like “Aisel” / “Aisel Health”) — each says why it wasn't merged</span></span></label>

            <div class="row" style="gap:8px">
              <button class="btn" id="dd-preview" ${d.busy ? "disabled" : ""}>${d.busy && !p ? "Scanning…" : "Preview"}</button>
              <span class="dim" style="font-size:11.5px">A preview changes nothing.</span>
            </div>

            ${p && p.dry_run ? `
              <div class="stack" style="gap:8px;border-top:1px solid var(--border);padding-top:10px">
                <div class="row wrap" style="gap:14px;font-size:13px">
                  <span><strong>${p.merge_count}</strong> safe to merge</span>
                  <span class="dim">${heldTotal} same-name held back</span>
                  <span class="dim">${p.near_count} near-name (never merged)</span>
                  <span class="dim">of ${p.records_total} records</span>
                </div>
                ${heldTotal ? `<div class="dim" style="font-size:12px">Held back: ${Object.entries(p.held).map(([k, v]) => `${v} × ${esc(k)}`).join(" · ")}</div>` : ""}
                ${pairRows ? `<div class="stack" style="gap:3px;max-height:190px;overflow-y:auto">${pairRows}
                  ${p.merge_count > p.merge_preview.length ? `<div class="dim" style="font-size:12px">…and ${p.merge_count - p.merge_preview.length} more</div>` : ""}</div>` : ""}
                <div class="row wrap" style="gap:10px;align-items:center">
                  <button class="btn btn--primary" id="dd-apply" ${d.busy || (!p.merge_count && !(d.includeReview && (p.near_count || heldTotal))) ? "disabled" : ""}>
                    ${d.busy ? "Working…" : p.merge_count ? `Merge ${Math.min(p.merge_count, 300)} pair${Math.min(p.merge_count, 300) === 1 ? "" : "s"}${d.includeReview ? " + queue the rest" : ""}` : "Queue for review"}</button>
                  <span class="dim" style="font-size:11.5px">Takes a backup first. Every merge can be undone (Review Inbox → Recent merges).
                    ${p.merge_count > 300 ? "Up to 300 per click — run it again for the rest." : ""}</span>
                </div>
              </div>` : ""}

            ${d.result ? `<div class="row" style="gap:8px;font-size:13px;border-top:1px solid var(--border);padding-top:10px">
              ${d.result.blocked ? `<span style="color:var(--danger,#c0392b)">Nothing was merged — ${esc(d.result.blocked)}</span>`
                : `<span>✔ Merged <strong>${d.result.merged || 0}</strong>${d.result.failed ? `, ${d.result.failed} failed` : ""}${d.result.staged_reviews ? `, queued ${d.result.staged_reviews} for review` : ""}${d.result.remaining ? `, ${d.result.remaining} left — run again` : ""}.</span>
                   <a href="#/reviews" class="dim">Review Inbox → Recent merges to undo</a>`}
            </div>` : ""}
          </div>
        </div>`;

      dedupPanel.querySelector("#dd-close").addEventListener("click", () => {
        d.open = false; buildSearchCard(); renderDedupPanel();
      });
      dedupPanel.querySelectorAll('input[name="dd-scope"]').forEach((r) =>
        r.addEventListener("change", (e) => { d.scope = e.target.value; d.plan = null; d.result = null; renderDedupPanel(); }));
      dedupPanel.querySelector("#dd-review").addEventListener("change", (e) => {
        d.includeReview = e.target.checked; d.plan = null; d.result = null; renderDedupPanel();
      });
      dedupPanel.querySelector("#dd-preview").addEventListener("click", () => runDedup(true));
      dedupPanel.querySelector("#dd-apply")?.addEventListener("click", () => runDedup(false));
    }

    async function runDedup(dryRun) {
      const d = state.dedup;
      if (d.busy) return;
      const p = d.plan;
      if (!dryRun && !confirmAction(
        `Merge ${Math.min(p.merge_count, 300)} duplicate pair${p.merge_count === 1 ? "" : "s"}` +
        `${d.scope === "selected" ? " (duplicates of your selected records)" : " across the whole database"}?\n\n` +
        `A backup is taken first and every merge can be undone from the Review Inbox.`)) return;
      d.busy = true; d.result = null;
      if (dryRun) d.plan = null;
      renderDedupPanel();
      try {
        const res = await api.dedupRun(dedupIds(), { dryRun, includeReview: d.includeReview });
        if (dryRun) d.plan = res;
        else {
          d.result = res; d.plan = null;
          if (res.merged) { toast(`Merged ${res.merged} duplicate${res.merged === 1 ? "" : "s"}`); state.selectedIds.clear(); load(); }
        }
      } catch (err) {
        toast(`Deduplicate failed: ${err.message}`, "error");
      } finally {
        d.busy = false;
        renderDedupPanel();
      }
    }

    /* Phase Q2: bulk verify/recheck on the human-selected set. Both trigger
       endpoints are fire-and-forget (queue on the GPU mutex, no synchronous
       run_id) — the SAME convention every other trigger in this dashboard
       already follows, so we discover the real run_id by polling
       /ingestion/status right after triggering, matching current_run.kind.
       Once found it's stashed via recordBatch() so the Review Inbox can
       offer it as a "recent batch" to filter by (see reviews.js). */
    async function runSelectedVerification(kind) {
      const ids = [...state.selectedIds];
      const n = ids.length;
      const isWebVerify = kind === "web-verify";
      const runKind = isWebVerify ? "web_verify_selected" : "recheck_selected";
      const label = isWebVerify ? "Web-verify" : "Recheck";

      try {
        await (isWebVerify ? api.webVerifySelected(ids) : api.recheckSelected(ids));
      } catch (err) {
        toast(`${label} failed to start: ${err.message}`, "error");
        return;
      }
      toast(`${label} queued for ${n} startup${n === 1 ? "" : "s"} — finding its batch id…`);
      state.selectedIds.clear();
      renderResults();

      // Poll briefly for the run to appear as current_run — it may already
      // be queued behind another GPU-mutex job, so tolerate a short wait.
      let runId = null;
      for (let i = 0; i < 10 && !runId; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        try {
          const status = await api.ingestionStatus();
          if (status.current_run?.kind === runKind) runId = status.current_run.run_id;
        } catch { /* transient — keep trying */ }
      }

      if (runId) {
        recordBatch({ run_id: runId, kind: runKind, label, count: n });
        toast(`${label} batch queued (${n} startup${n === 1 ? "" : "s"}) — click to watch it in the Review Inbox`, "ok", () => {
          navigate(`#/reviews?run_id=${runId}`);
        });
      } else {
        toast(`${label} is running — check the Ingestion page for progress, then filter the Review Inbox by batch once it completes`);
      }
    }

    /* DACH, or one country whatever its spelling in the record. In both modes. */
    function placeSelect() {
      const c = state.countries, on = state.filters.place;
      const opt = (v, label, n) => `<option value="${esc(v)}" ${on === v ? "selected" : ""}>${esc(label)} (${n})</option>`;
      return `<select class="select" style="max-width:210px" id="f-place" title="Only startups from this region or country">
        <option value="">${c ? "All countries" : "Loading countries…"}</option>
        ${c ? opt("dach", "DACH", c.dach) + c.countries.map((x) => opt(x.name, x.name, x.count)).join("")
              + (state.mode === "keyword" ? opt("none", "No country known", c.none) : "") : ""}
      </select>`;
    }

    function buildSearchCard() {
      searchCard.innerHTML = `
        <div class="row wrap" style="gap:10px">
          <div class="row" style="background:var(--surface-2);border-radius:var(--radius-sm);padding:2px;flex:none">
            <button class="btn btn--sm ${state.mode === "keyword" ? "btn--primary" : "btn--ghost"}" data-mode="keyword">Keyword</button>
            <button class="btn btn--sm ${state.mode === "semantic" ? "btn--primary" : "btn--ghost"}" data-mode="semantic">Semantic (AI)</button>
          </div>
          <input class="input grow" id="q-input" placeholder="${state.mode === "semantic"
            ? "Describe what you're looking for — e.g. 'climate startups in Munich raising seed'"
            : "Search anything — name, topic, city, tags… (typos and umlauts are fine)"}" value="${esc(state.q)}" style="min-width:240px" autocomplete="off" spellcheck="false">
          ${state.mode === "semantic" ? `<button class="btn btn--primary" id="semantic-go">Search</button>` : ""}
          <button class="btn" id="export-csv">⬇ Export CSV</button>
          <button class="btn ${state.dedup.open ? "btn--primary" : ""}" id="dedup-toggle"
            title="Find duplicate records and merge the safe ones — on everything, or only on the records you have selected">🔗 Deduplicate</button>
        </div>
        ${state.mode === "keyword" ? `
          <div class="row wrap" style="gap:8px;margin-top:10px">
            <select class="select" style="max-width:200px" id="f-thesis" title="Rank &amp; filter by relevance to a stakeholder's interests or an ad-hoc theme">
              <option value="">${state.theses ? "Relevant to…" : "Loading theses…"}</option>
              ${(state.theses || []).map((t) =>
                `<option value="${esc(t.id)}" ${state.thesis === t.id ? "selected" : ""}>${esc(t.name)}</option>`).join("")}
            </select>
            ${!state.thesis ? `
              <button class="btn btn--sm ${state.priorityFirst ? "btn--primary" : "btn--ghost"}" id="priority-toggle"
                title="Sort by priority signals first: a stakeholder thesis match (e.g. SÜDPACK's packaging focus), B2B, and GmbH each count — more matches ranks higher">
                ⭐ Priority first
              </button>` : ""}
            <input class="input" style="max-width:150px" id="f-industry" placeholder="Industry" value="${esc(state.filters.industry)}">
            ${placeSelect()}
            <input class="input" style="max-width:130px" id="f-city" placeholder="City" value="${esc(state.filters.city)}">
            <input class="input" style="max-width:150px" id="f-tech_cluster" placeholder="Tech cluster" value="${esc(state.filters.tech_cluster)}">
            <input class="input" style="max-width:140px" id="f-funding_stage" placeholder="Funding stage" value="${esc(state.filters.funding_stage)}">
            <select class="select" style="max-width:170px" id="f-score_tier">
              <option value="">All tiers</option>
              ${["PRIORITY", "HIGH_QUALITY_LEAD", "INTERESTING", "EARLY_DISCOVERY", "WEAK_SIGNAL"].map((t) =>
                `<option value="${t}" ${state.filters.score_tier === t ? "selected" : ""}>${t.replace(/_/g, " ")}</option>`).join("")}
            </select>
            <input class="input" style="max-width:110px" id="f-employee_count" placeholder="Employees" value="${esc(state.filters.employee_count)}">
            <select class="select" style="max-width:190px" id="f-founded" title="The founding year decides whether a company still counts as a startup">
              <option value="">Any founding year</option>
              ${[["missing", "Year missing"], ["unproven", "Year not proven"], ["conflict", "Sources disagree"], ["proven", "Year proven"], ["too_old", "Too old for a startup"]].map(([v, label]) =>
                `<option value="${v}" ${state.filters.founded === v ? "selected" : ""}>${label}</option>`).join("")}
            </select>
            <select class="select" style="max-width:150px" id="f-verification_status">
              <option value="">Any verification</option>
              ${["unverified", "verified", "flagged"].map((s) =>
                `<option value="${s}" ${state.filters.verification_status === s ? "selected" : ""}>${s}</option>`).join("")}
            </select>
            <select class="select" style="max-width:150px" id="f-interest_status" title="Manual Interested/Not Interested marking">
              <option value="">Any interest</option>
              ${[["interested", "👍 Interested"], ["not_interested", "👎 Not interested"], ["unset", "— Unmarked"]].map(([v, label]) =>
                `<option value="${v}" ${state.filters.interest_status === v ? "selected" : ""}>${label}</option>`).join("")}
            </select>
            <select class="select" style="max-width:130px" id="f-business_model" title="B2B is the stated scouting priority">
              <option value="">Any model</option>
              ${["B2B", "B2C", "B2B2C", "Unclear"].map((v) =>
                `<option value="${v}" ${state.filters.business_model === v ? "selected" : ""}>${v}</option>`).join("")}
            </select>
            <select class="select" style="max-width:130px" id="f-is_gmbh" title="GmbH is the stated scouting priority">
              <option value="">Any legal form</option>
              <option value="true" ${state.filters.is_gmbh === "true" ? "selected" : ""}>🏢 GmbH only</option>
              <option value="false" ${state.filters.is_gmbh === "false" ? "selected" : ""}>Non-GmbH only</option>
            </select>
            <select class="select" style="max-width:200px" id="f-source_url" title="Filter to startups extracted from one source website — useful for a manual verification pass, site by site">
              <option value="">${state.sourceSites ? "All source websites" : "Loading sources…"}</option>
              ${(state.sourceSites || []).map((s) =>
                `<option value="${esc(s.label)}" ${state.filters.source_url === s.label ? "selected" : ""}>${esc(s.label)} (${s.count})</option>`).join("")}
            </select>
            ${Object.values(state.filters).some(Boolean) || state.thesis || state.priorityFirst ? `<button class="btn btn--ghost btn--sm" id="clear-filters">Clear filters</button>` : ""}
          </div>` : `<div class="row wrap" style="gap:8px;margin-top:10px">${placeSelect()}</div>`}`;

      searchCard.querySelectorAll("[data-mode]").forEach((btn) =>
        btn.addEventListener("click", () => {
          state.mode = btn.dataset.mode;
          state.aiAnalysis = null;
          if (state.mode === "semantic" && state.filters.place === "none") state.filters.place = "";
          buildSearchCard();
          if (state.mode === "keyword") load();
          else resultsRegion.innerHTML = `<div class="empty">Type a query above and press Search</div>`;
        }));

      const qInput = searchCard.querySelector("#q-input");
      const typed = () => {
        if (qInput.value === state.q) return;
        state.q = qInput.value;
        if (!state.q.trim()) state.userSorted = false;   // cleared search → back to the normal order
        if (state.mode === "keyword") { state.offset = 0; load(); }
      };
      qInput.addEventListener("input", debounce(typed, 180));
      qInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && state.mode === "semantic") runSemantic();
        else if (e.key === "Enter") typed();                       // no waiting for the pause
        else if (e.key === "Escape" && qInput.value) { qInput.value = ""; typed(); }
      });
      searchCard.querySelector("#semantic-go")?.addEventListener("click", runSemantic);
      searchCard.querySelector("#export-csv").addEventListener("click", () => downloadCsv(state.lastRows));
      searchCard.querySelector("#dedup-toggle").addEventListener("click", () => {
        state.dedup.open = !state.dedup.open;
        buildSearchCard();
        renderDedupPanel();
      });

      if (state.mode === "semantic") {
        searchCard.querySelector("#f-place").addEventListener("change", (e) => {
          state.filters.place = e.target.value;
          if (searchCard.querySelector("#q-input").value.trim()) runSemantic();
        });
      }
      if (state.mode === "keyword") {
        for (const key of Object.keys(state.filters)) {
          const input = searchCard.querySelector(`#f-${key}`);
          if (!input) continue;
          const evt = input.tagName === "SELECT" ? "change" : "input";
          input.addEventListener(evt, debounce(() => {
            state.filters[key] = input.value;
            state.offset = 0;
            load();
          }, evt === "input" ? 300 : 0));
        }
        searchCard.querySelector("#f-thesis")?.addEventListener("change", (e) => {
          state.thesis = e.target.value;
          if (state.thesis) state.priorityFirst = false; // thesis ranking already surfaces priority via priority_match
          state.offset = 0;
          buildSearchCard();
          load();
        });
        searchCard.querySelector("#priority-toggle")?.addEventListener("click", () => {
          state.priorityFirst = !state.priorityFirst;
          state.offset = 0;
          buildSearchCard();
          load();
        });
        searchCard.querySelector("#clear-filters")?.addEventListener("click", () => {
          for (const k in state.filters) state.filters[k] = "";
          state.thesis = "";
          state.priorityFirst = false;
          state.offset = 0;
          buildSearchCard();
          load();
        });
      }
    }

    async function runSemantic() {
      const q = searchCard.querySelector("#q-input").value.trim();
      if (!q) { toast("Enter a query first", "error"); return; }
      const place = state.filters.place || undefined;

      // Two phases, because the two halves of this search cost wildly
      // different amounts. The vector lookup is ~60ms; the AI report is a
      // 14B call that queues on the same GPU mutex as ingestion, so during a
      // sweep it genuinely takes minutes. Previously both were one request,
      // which meant the RESULTS waited on the REPORT and a mid-sweep search
      // looked broken for minutes while working perfectly. Now the matches
      // paint immediately and the report fills in behind them.
      state.aiAnalysis = null;
      resultsRegion.innerHTML = `<div class="table-wrap"><div class="skeleton" style="height:240px"></div></div>`;

      let rows;
      try {
        const fast = await api.semanticSearch(q, {
          limit: 30, synthesize: false, searchTimeout: 45000, place,
        });
        rows = (fast.startups || []).map((s) => ({ ...s, id: s.id }));
        state.lastRows = rows;
        state.lastTotal = fast.total_found ?? rows.length;
        renderResults();
      } catch (err) {
        resultsRegion.innerHTML = `<div class="empty"><div class="empty__title">Search failed</div><div>${esc(err.message)}</div></div>`;
        return;
      }

      if (!rows.length) return;   // nothing to write a report about

      // Phase 2. The wait note still matters — it's now the only thing the
      // user is actually waiting for, and it says whether the queue is the
      // reason rather than leaving someone guessing.
      let waitNote = "this can take up to a minute…";
      try {
        const st = await api.ingestionStatus();
        if (st.current_run) waitNote = "an ingestion run is in progress, so this may take several minutes — it's queued, not stuck…";
      } catch { /* status check is best-effort; fall back to the default note */ }

      const pending = document.createElement("div");
      pending.className = "card";
      pending.style.marginBottom = "var(--gap)";
      pending.innerHTML = `<div class="row" style="gap:10px;padding:6px 0">
        <span class="spinner"></span>
        <span class="dim">Writing the AI analysis — ${waitNote}</span></div>`;
      resultsRegion.prepend(pending);

      try {
        const full = await api.semanticSearch(q, { limit: 30, place });
        // Ignore a late response if the user has since searched for
        // something else — otherwise a slow report lands on new results.
        if (searchCard.querySelector("#q-input").value.trim() !== q || state.filters.place !== (place || "")) return;
        state.aiAnalysis = full.ai_analysis;
        renderResults();
      } catch (err) {
        pending.innerHTML = `<div class="dim" style="padding:6px 0">
          AI analysis unavailable (${esc(err.message)}) — the ${rows.length} matches above are unaffected.</div>`;
      }
    }

    /* Mark the typed words inside a name — the eye finds why a row matched. */
    function highlight(text) {
      const safe = esc(text);
      const words = state.q.trim().split(/\s+/).filter((w) => w.length >= 2)
        .map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
      if (!words.length || state.mode !== "keyword") return safe;
      // Split the RAW text and escape each piece, so a word can never land
      // inside an entity like &amp;.
      return String(text ?? "").split(new RegExp(`(${words.join("|")})`, "gi"))
        .map((part, i) => (i % 2 ? `<mark>${esc(part)}</mark>` : esc(part))).join("");
    }

    function bestMatchOrder() {
      return Boolean(state.q.trim()) && !state.userSorted && !state.priorityFirst;
    }

    async function load() {
      // Keep the current rows on screen, dimmed, instead of blanking the
      // table on every keystroke — the flash is what made typing feel slow.
      const seq = ++state.loadSeq;
      if (resultsRegion.querySelector("table")) {
        resultsRegion.style.opacity = "0.55";
        resultsRegion.setAttribute("aria-busy", "true");
      } else {
        resultsRegion.innerHTML = `<div class="table-wrap"><div class="skeleton" style="height:300px"></div></div>`;
      }
      try {
        const filters = Object.fromEntries(Object.entries(state.filters).filter(([, v]) => v));
        const res = await api.listStartups({
          q: state.q.trim() || undefined, ...filters,
          thesis: state.thesis || undefined,
          sort: state.priorityFirst ? "priority" : bestMatchOrder() ? "relevance" : state.sort,
          order: state.order,
          limit: state.limit, offset: state.offset,
        });
        if (seq !== state.loadSeq) return;      // a newer search is already on its way
        state.lastRows = res.startups || [];
        state.lastTotal = res.total ?? 0;
        renderResults();
      } catch (err) {
        if (seq !== state.loadSeq) return;
        resultsRegion.innerHTML = `<div class="empty"><div class="empty__title">Couldn't load startups</div><div>${esc(err.message)}</div></div>`;
      } finally {
        if (seq === state.loadSeq) {
          resultsRegion.style.opacity = "";
          resultsRegion.removeAttribute("aria-busy");
        }
      }
    }


    /* Column picker (Phase 1).
       Checkboxes only — no drag-to-reorder. Columns render in catalogue order
       whatever order they were ticked, which keeps the layout stable and
       predictable; adding and removing is what people actually want, and
       reordering is a much larger interaction for much less benefit.

       Name is deliberately absent from the list: it is always first and never
       optional, because a row you cannot identify is not a row. */
    function buildColumnBar() {
      const bar = document.createElement("div");
      bar.className = "row";
      bar.style.cssText = "gap:8px;align-items:center;margin-bottom:8px";
      const chosen = new Set(state.columns);
      bar.innerHTML = `
        <span class="grow"></span>
        <div style="position:relative">
          <button class="btn btn--ghost btn--sm" id="col-toggle">⚙ Columns (${chosen.size})</button>
          <div id="col-menu" class="card hidden"
               style="position:absolute;right:0;top:calc(100% + 5px);z-index:40;min-width:230px;
                      padding:10px;max-height:340px;overflow:auto;box-shadow:0 8px 26px rgba(0,0,0,.35)">
            <div class="stack" style="gap:5px">
              ${ALL_COLUMNS.map(([key, label]) => `
                <label class="row" style="gap:7px;cursor:pointer;font-size:12.5px">
                  <input type="checkbox" data-col="${esc(key)}" ${chosen.has(key) ? "checked" : ""}>
                  <span>${esc(label)}</span>
                </label>`).join("")}
            </div>
            <div class="row" style="gap:6px;margin-top:9px;padding-top:9px;border-top:1px solid var(--border)">
              <button class="btn btn--ghost btn--sm" id="col-reset">Reset to default</button>
            </div>
          </div>
        </div>`;

      const menu = bar.querySelector("#col-menu");
      bar.querySelector("#col-toggle").addEventListener("click", (e) => {
        e.stopPropagation();
        menu.classList.toggle("hidden");
      });
      menu.addEventListener("click", (e) => e.stopPropagation());
      // Close on an outside click, once — re-registered each render, so it is
      // removed with the element rather than accumulating listeners.
      document.addEventListener("click", () => menu.classList.add("hidden"), { once: true });

      menu.querySelectorAll("input[data-col]").forEach((cb) =>
        cb.addEventListener("change", () => {
          const keys = [...menu.querySelectorAll("input[data-col]:checked")].map((x) => x.dataset.col);
          if (!keys.length) {
            toast("Keep at least one column besides the name", "error");
            cb.checked = true;
            return;
          }
          state.columns = keys;
          saveColumnKeys(keys);
          renderResults();
        }));
      menu.querySelector("#col-reset").addEventListener("click", () => {
        state.columns = defaultColumnKeys();
        saveColumnKeys(state.columns);
        renderResults();
      });
      return bar;
    }

    function renderResults() {
      resultsRegion.innerHTML = "";

      if (state.aiAnalysis) {
        const aiCard = document.createElement("div");
        aiCard.className = "card";
        aiCard.style.marginBottom = "var(--gap)";
        aiCard.innerHTML = `<div class="card__head"><span class="card__title">AI analysis</span></div>
                             <div style="white-space:pre-wrap;font-size:13px;line-height:1.6">${esc(state.aiAnalysis)}</div>`;
        resultsRegion.appendChild(aiCard);
      }

      const rows = state.lastRows;
      if (!rows.length) {
        resultsRegion.insertAdjacentHTML("beforeend",
          `<div class="empty"><div class="empty__title">No startups match${state.q.trim() ? ` “${esc(state.q.trim())}”` : ""}</div><div>${
            Object.values(state.filters).some(Boolean) ? "Some filters are set — try clearing them, or " : "Try "}fewer or different words, or the Semantic (AI) mode to search by meaning</div></div>`);
        return;
      }

      // Relevance only applies to keyword-mode results (semantic-search rows
      // come back with a different shape and never carry relevance_score) —
      // gate on both so a thesis selected earlier doesn't leave a stale,
      // always-"—" column showing once the user switches to semantic search.
      const thesisActive = Boolean(state.thesis) && state.mode === "keyword";
      const sortLocked = thesisActive || state.priorityFirst; // both override the clickable-column sort with their own ordering
      // Name is always first and never optional. Everything after it comes
      // from the saved selection, in catalogue order so the layout stays
      // stable however the boxes were ticked.
      const chosen = new Set(state.columns);
      const active = ALL_COLUMNS.filter(([k]) => chosen.has(k));
      const cols = [["name", "Company", true], ...(thesisActive ? [RELEVANCE_COLUMN] : []), ...active];

      // Phase Q2/Q3: a checkbox column, not part of `cols` (which drives the
      // sortable-header logic) — prepended directly in the markup, +1 on
      // every colspan. Selection is shared infrastructure: Q3's bulk
      // interest-marking uses it now, Q2's bulk verify/recheck reuses the
      // same state.selectedIds and toolbar.
      const wrap = document.createElement("div");
      wrap.className = "table-wrap";
      wrap.innerHTML = `
        <table class="table">
          <thead><tr>
            <th style="width:28px"><input type="checkbox" class="select-all" title="Select every row on this page · Shift+click a row box selects a range · Esc clears"></th>
            ${cols.map(([key, label, sortable]) => `
              <th ${sortable && !sortLocked ? `data-sort="${key}"` : ""}>
                ${esc(label)}${!sortLocked && !bestMatchOrder() && state.sort === key ? (state.order === "asc" ? " ↑" : " ↓") : ""}
              </th>`).join("")}
          </tr></thead>
          <tbody>
            ${rows.map((s) => `
              <tr data-id="${esc(s.id)}" data-tip="${esc(s.short_description, "")}">
                <td><input type="checkbox" class="row-select" data-id="${esc(s.id)}" ${state.selectedIds.has(s.id) ? "checked" : ""}></td>
                <td class="cell-company">
                  ${s.priority_match ? `<span title="Matches a priority thesis">⭐</span>` : ""}${s.business_model === "B2B" ? `<span title="B2B">🤝</span>` : ""}${s.is_gmbh ? `<span title="GmbH">🏢</span>` : ""}<strong>${highlight(s.name)}</strong>${MATCH_CHIP[s.match] || ""}
                </td>
                ${thesisActive ? `<td class="mono" title="${esc((s.matched_signals || []).join('; '), 'semantic match only')}">${s.relevance_score?.toFixed(2) ?? "—"}</td>` : ""}
                ${active.map(([key]) => `<td class="${key === "short_description" || key === "tags" ? "" : "nowrap"}">${(CELL[key] || (() => "—"))(s)}</td>`).join("")}
              </tr>
            `).join("")}
          </tbody>
        </table>`;
      // Append in order. insertBefore(bar, wrap) was wrong: wrap is created
      // above but not added to resultsRegion until the next line, so there was
      // no child to insert before and the whole render threw.
      resultsRegion.appendChild(buildColumnBar());
      resultsRegion.appendChild(wrap);

      // Detail/edit panel: a sibling of .table-wrap, not a colspan row inside
      // the <table> (see app.css's .detail-panel comment for why — an
      // in-table detail row forced the WHOLE table wider to fit the wide
      // edit form, and its own horizontal scrollbar ended up unreachable at
      // the bottom of a huge inflated table).
      const detailPanel = document.createElement("div");
      detailPanel.className = "detail-panel hidden";
      resultsRegion.appendChild(detailPanel);

      renderSelectionToolbar();

      // Header box, Shift+click ranges — selection.js, shared with every list.
      wireSelection(wrap, {
        ids: rows.map((r) => r.id), selected: state.selectedIds,
        onChange: () => {
          renderSelectionToolbar();
          wireSelectionBoxes();
        },
      });
      // Repaint just the boxes (a full renderResults would rebuild the table).
      function wireSelectionBoxes() {
        wrap.querySelectorAll(".row-select").forEach((cb) => { cb.checked = state.selectedIds.has(cb.dataset.id); });
        const all = wrap.querySelector(".select-all");
        const n = rows.filter((r) => state.selectedIds.has(r.id)).length;
        all.checked = rows.length > 0 && n === rows.length;
        all.indeterminate = n > 0 && n < rows.length;
      }

      // Guard on the MODE, not on the absence of an AI report. Those meant
      // the same thing until semantic search became two-phase (16 Sep 2026) —
      // now `aiAnalysis` is legitimately null while phase 1's matches are on
      // screen, and keying off it rendered offset pagination over a single
      // 30-row vector result whose Prev/Next called load() and silently
      // replaced the semantic matches with keyword ones.
      if (state.mode === "keyword") {
        const footer = document.createElement("div");
        footer.className = "row";
        footer.style.cssText = "justify-content:space-between;margin-top:10px;font-size:12px";
        const from = state.offset + 1, to = Math.min(state.offset + state.limit, state.lastTotal);
        footer.innerHTML = `
          <span class="dim">${state.q.trim() ? `${fmt.num(state.lastTotal)} result${state.lastTotal === 1 ? "" : "s"} for “${esc(state.q.trim())}”` : `${fmt.num(state.lastTotal)} total`} · showing ${state.lastTotal ? from : 0}–${to}${bestMatchOrder() ? " · best match first" : ""}</span>
          <span class="row" style="gap:6px">
            <button class="btn btn--sm" id="prev-page" ${state.offset === 0 ? "disabled" : ""}>← Prev</button>
            <button class="btn btn--sm" id="next-page" ${to >= state.lastTotal ? "disabled" : ""}>Next →</button>
          </span>`;
        resultsRegion.appendChild(footer);
        footer.querySelector("#prev-page")?.addEventListener("click", () => {
          state.offset = Math.max(0, state.offset - state.limit); load();
        });
        footer.querySelector("#next-page")?.addEventListener("click", () => {
          state.offset += state.limit; load();
        });
      }

      wrap.querySelectorAll("th[data-sort]").forEach((th) => th.addEventListener("click", () => {
        const key = th.dataset.sort;
        if (state.sort === key && !bestMatchOrder()) state.order = state.order === "asc" ? "desc" : "asc";
        else { state.sort = key; state.order = key === "name" ? "asc" : "desc"; }
        state.userSorted = true;
        if (state.mode === "keyword") load(); else renderResults();
      }));

      attachRowTooltip(wrap);

      wrap.querySelectorAll("tbody tr[data-id]").forEach((tr) => tr.addEventListener("click", () => {
        const id = tr.dataset.id;
        state.expandedId = state.expandedId === id ? null : id;
        wrap.querySelectorAll("tbody tr[data-id]").forEach((r) => r.classList.toggle("is-selected", r.dataset.id === state.expandedId));
        if (state.expandedId) {
          detailPanel.classList.remove("hidden");
          openDetail(detailPanel, id);
        } else {
          detailPanel.classList.add("hidden");
          detailPanel.innerHTML = "";
        }
      }));
    }

    /** The drawer's web-check panel: running, or what the last check found. */
    function renderWebCheck(panel, btn, st) {
      if (isRunning(st.job)) {
        btn.disabled = true;
        btn.textContent = st.job.status === "queued" ? "🌐 Waiting for the AI…" : "🌐 Checking the web…";
        panel.innerHTML = `<div class="row" style="gap:8px;padding:8px 0"><span class="spinner"></span>
          <span class="dim" style="font-size:12px">${st.job.status === "queued"
            ? "Queued — it starts as soon as the AI is free. You can leave this page; you'll get a message when it's done."
            : "Searching the web and reading the company's own site. You can leave this page; you'll get a message when it's done."}</span></div>`;
        return;
      }
      btn.disabled = false;
      btn.textContent = "🌐 Verify now (web)";
      const r = st.result;
      if (!r) { panel.innerHTML = ""; return; }
      const fresh = freshResult(st);
      const note = st.job && st.job.finished_at && !fresh
        ? `<div class="dim" style="font-size:12px;margin-bottom:8px">${esc(webCheckLine("Latest check", st))}. Below: the check before that.</div>` : "";
      const filled = Object.entries(r.filled || {});
      const waiting = Object.entries(r.waiting || {});
      const runId = st.job?.result?.run_id;
      const src = (u) => u ? ` <a href="${esc(u)}" target="_blank" rel="noopener" style="font-size:11px">source</a>` : "";
      panel.innerHTML = `
        <div class="card" style="background:var(--surface-2)">
          ${note}
          <div style="font-size:13px;line-height:1.5">${r.identity_match === false ? "⚠️ Could not confirm this is the right company: " : ""}${esc(r.summary || "Checked on the web.")}</div>
          ${filled.length ? `<div style="margin-top:10px;font-size:12px"><strong>Filled in</strong>
            <ul style="margin:4px 0 0 16px;padding:0">${filled.map(([f, c]) => `<li>${esc(f.replace(/_/g, " "))}: ${esc(c.value)}${src(c.source_url)}</li>`).join("")}</ul></div>` : ""}
          ${waiting.length ? `<div style="margin-top:10px;font-size:12px"><strong>Waiting for you in the Review Inbox</strong> — differs from what's stored
            <ul style="margin:4px 0 0 16px;padding:0">${waiting.map(([f, c]) => `<li>${esc(f.replace(/_/g, " "))}: ${esc(c.old, "—")} → ${esc(c.new, "—")}${src(c.source_url)}</li>`).join("")}</ul>
            <button class="btn btn--sm" id="wv-review-btn" style="margin-top:6px">Open in the Review Inbox</button></div>` : ""}
          ${!filled.length && !waiting.length && r.identity_match !== false ? `<div class="dim" style="font-size:12px;margin-top:6px">Nothing new to add.</div>` : ""}
          ${(r.sources || []).length ? `<details style="margin-top:10px;font-size:12px"><summary class="dim">Pages read (${r.sources.length})</summary>
            <ul style="margin:4px 0 0 16px;padding:0">${r.sources.map((x) => `<li><a href="${esc(x.url)}" target="_blank" rel="noopener">${esc(x.title || x.url)}</a>${x.own_site ? " · own website" : ""}</li>`).join("")}</ul></details>` : ""}
          <div class="dim" style="font-size:11px;margin-top:8px">Checked ${r.checked_at ? fmt.dateTime(r.checked_at) : ""}</div>
        </div>`;
      panel.querySelector("#wv-review-btn")?.addEventListener("click", () =>
        navigate(runId ? `#/reviews?run_id=${runId}` : "#/reviews"));
    }

    /** Phase P-4: render the similar-startups table + AI verdict from a compare response. */
    function renderComparePanel(panel, res) {
      const rows = res.similar || [];
      if (!rows.length) {
        panel.innerHTML = `<div class="dim" style="font-size:12px;padding:8px 0">${esc(res.ai_verdict || "No similar startups found in the database yet.")}</div>`;
        return;
      }
      panel.innerHTML = `
        <div class="table-wrap">
          <table class="table">
            <thead><tr><th>Name</th><th>Industry / Cluster</th><th>Location</th><th>Stage</th><th>Score</th><th>Verified</th></tr></thead>
            <tbody>
              ${rows.map((s) => `
                <tr>
                  <td><strong>${esc(s.name)}</strong>${s.website ? ` <a href="${esc(s.website)}" target="_blank" rel="noopener" style="font-size:11px">↗</a>` : ""}</td>
                  <td class="dim">${esc(s.industry, "—")} / ${esc(s.tech_cluster, "—")}</td>
                  <td class="dim">${esc(s.city, "—")}, ${esc(s.country, "—")}</td>
                  <td class="dim">${esc(s.funding_stage, "—")}</td>
                  <td class="mono">${s.enrichment_score ?? "—"}</td>
                  <td>${verificationBadge(s.verification_status)}</td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>
        <div class="card" style="background:var(--surface-2);margin-top:10px">
          <div class="dim" style="font-size:11px;text-transform:uppercase;letter-spacing:.06em;margin-bottom:6px">🤖 AI verdict — which to suggest</div>
          <div style="font-size:13px;line-height:1.6;white-space:pre-wrap">${esc(res.ai_verdict, "—")}</div>
        </div>`;
    }

    async function openDetail(cell, id) {
      cell.innerHTML = `<div class="row" style="padding:16px;gap:8px"><span class="spinner"></span><span class="dim">Loading…</span></div>`;
      let s;
      try { s = await api.getStartup(id); }
      catch (err) { cell.innerHTML = `<div class="empty">${esc(err.message)}</div>`; return; }

      const breakdown = s.score_breakdown?.categories || {};
      cell.innerHTML = `
        <div class="stack" style="padding:16px;gap:16px;background:var(--surface-2);border-radius:var(--radius-sm)">
          <div class="row" style="gap:10px;align-items:center">
            ${interestBadge(s.interest_status)}
            <span class="grow"></span>
            <button class="btn btn--sm" id="mark-interested-btn">👍 Interested</button>
            <button class="btn btn--sm" id="mark-not-interested-btn">👎 Not interested</button>
            ${s.interest_status ? `<button class="btn btn--ghost btn--sm" id="mark-clear-btn">— Clear</button>` : ""}
          </div>
          <div class="card">
            <div class="dt-head" style="margin-bottom:14px">
              <div class="stack" style="gap:3px;min-width:0">
                <span class="dt-title">${esc(s.name)}</span>
                ${s.website ? `<a href="${esc(s.website)}" target="_blank" rel="noopener" style="font-size:12.5px">${esc(s.website.replace(/^https?:\/\//, ""))}</a>` : `<span class="dim" style="font-size:12.5px">no website</span>`}
              </div>
              <span class="grow"></span>
              <div class="row" style="gap:6px;flex-wrap:wrap">
                ${verificationBadge(s.verification_status)}
                ${s.score_tier ? `<span class="chip ${tierChipClass(s.score_tier)}">${esc(s.score_tier.replace(/_/g, " ").toLowerCase())}</span>` : ""}
              </div>
            </div>

            ${s.short_description ? `<div class="dt-prose" style="margin-bottom:13px"><strong>${esc(s.short_description)}</strong></div>` : ""}
            ${s.description ? `<div class="dt-prose dim" style="margin-bottom:15px">${esc(s.description)}</div>` : ""}

            <div class="dt-grid">
              <div class="dt-field"><span class="dt-label">Location</span><span class="dt-value">${esc([s.city, s.country].filter(Boolean).join(", "), "\u2014")}</span></div>
              <div class="dt-field"><span class="dt-label">Industry</span><span class="dt-value">${esc(s.industry, "\u2014")}</span></div>
              <div class="dt-field"><span class="dt-label">Cluster</span><span class="dt-value">${esc(s.tech_cluster, "\u2014")}</span></div>
              <div class="dt-field"><span class="dt-label">Founded</span><span class="dt-value">${foundedProof(s)}</span></div>
              <div class="dt-field"><span class="dt-label">Employees</span><span class="dt-value">${esc(s.employee_count, "\u2014")}</span></div>
              <div class="dt-field"><span class="dt-label">Stage</span><span class="dt-value">${esc(s.funding_stage, "\u2014")}</span></div>
              <div class="dt-field"><span class="dt-label">Model</span><span class="dt-value">${esc(s.business_model, "\u2014")}${s.is_gmbh ? " \u00b7 GmbH" : ""}</span></div>
              <div class="dt-field"><span class="dt-label">Contact</span><span class="dt-value">${esc(s.contact_info, "\u2014")}</span></div>
            </div>

            ${(s.tags || []).length ? `
              <div class="dt-field" style="margin-top:15px">
                <span class="dt-label" style="margin-bottom:5px">Tags</span>
                <div class="row" style="gap:5px;flex-wrap:wrap">
                  ${(s.tags || []).map((t) => `<span class="chip">${esc(t)}</span>`).join("")}
                </div>
              </div>` : ""}
          </div>

          <div class="grid-2">
            <div class="card">
              <div class="card__head"><span class="card__title">Score breakdown</span></div>
              <div class="stack" style="gap:8px">
                <div class="row"><strong style="font-size:20px">${s.enrichment_score ?? "—"}</strong>
                  <span class="chip ${tierChipClass(s.score_tier)}">${esc((s.score_tier || "unscored").replace(/_/g, " "))}</span>
                  <span class="dim" style="margin-left:auto;font-size:12px">confidence ${s.source_confidence ?? "—"}</span></div>
                ${Object.entries(breakdown).map(([key, cat]) => `
                  <div>
                    <div class="row" style="font-size:12px"><span class="dim">${esc(key.replace(/_/g, " "))}</span>
                      <span class="mono" style="margin-left:auto">${cat.score}/${cat.max}</span></div>
                    <div style="background:var(--surface);border-radius:4px;height:6px;overflow:hidden;margin-top:3px">
                      <span style="display:block;height:100%;width:${(cat.score / cat.max) * 100}%;background:var(--meter)"></span>
                    </div>
                  </div>`).join("") || `<div class="dim" style="font-size:12px">Not yet scored</div>`}
              </div>
            </div>
          </div>

          <div class="card" id="usecases-card">
            <div class="card__head">
              <span class="card__title">Use cases &amp; contact</span>
              <span class="dim" style="margin-left:auto;font-size:12px">partner requests it is in</span>
            </div>
            <div id="usecases-body"><div class="dim" style="font-size:12px">Loading…</div></div>
          </div>

          <div class="card" id="history-card">
            <div class="card__head">
              <span class="card__title">History</span>
              <span class="dim" style="margin-left:auto;font-size:12px">what changed, newest first</span>
            </div>
            <div id="history-body"><div class="dim" style="font-size:12px">Loading…</div></div>
          </div>

          <div class="card">
            <div class="card__head">
              <span class="card__title">Provenance</span>
              <span class="dim" style="margin-left:auto;font-size:12px">Extracted ${fmt.dateTime(s.extracted_at)}</span>
            </div>
            ${(s.source_history || []).length ? `
              <div class="stack" style="gap:8px">
                ${s.source_history.map((h) => `
                  <div class="row" style="font-size:12px;align-items:flex-start">
                    <span class="chip" style="flex:none">${esc(h.source || "?")}</span>
                    <span class="grow">${h.url
                      ? `<a href="${esc(h.url)}" target="_blank" rel="noopener">${esc(h.source_name || h.sender || h.url)}</a>`
                      : esc(h.source_name || h.sender || "")}${h.subject ? ` — "${esc(h.subject)}"` : ""}</span>
                    <span class="dim" style="flex:none">${fmt.dateTime(h.extracted_at || h.date)}</span>
                  </div>`).join("")}
              </div>` : `<div class="dim" style="font-size:12px">No source history</div>`}
          </div>

          <div class="card">
            <div class="card__head">
              <span class="card__title">Verification</span>
              ${verificationBadge(s.verification_status)}
              <span class="dim" style="margin-left:auto;font-size:12px">${s.verified_at ? `Last checked ${fmt.dateTime(s.verified_at)}` : "Not yet rechecked"}</span>
            </div>
            ${s.verification_notes
              ? `<div style="font-size:13px;line-height:1.6">${esc(s.verification_notes)}</div>`
              : `<div class="dim" style="font-size:12px">${s.source_excerpt
                  ? "Awaiting recheck — press “Recheck now” on the Ingestion page."
                  : "No source excerpt on file (predates the grounding system) — will be flagged for manual review on next recheck."}</div>`}
            <div class="row" style="margin-top:10px">
              <button class="btn btn--sm" id="web-verify-btn" title="Search the web and read the company's own site. Runs in the background: empty fields are filled with their source, anything that differs from what's stored goes to the Review Inbox">
                🌐 Verify now (web)
              </button>
            </div>
            <div id="web-verify-panel" style="margin-top:10px"></div>
          </div>

          <div class="card">
            <div class="card__head">
              <span class="card__title">Compare similar</span>
              <button class="btn btn--sm" style="margin-left:auto" id="compare-btn" title="Find other startups doing basically the same thing, with an AI verdict on which is stronger to suggest">
                ⚖️ Compare similar
              </button>
            </div>
            <div id="compare-panel"></div>
          </div>

          <div class="card" id="edit-card">
            <div class="card__head"><span class="card__title">Edit</span></div>
            <form id="edit-form" class="stack" style="gap:10px">
              <div class="grid-2">
                ${EDITABLE_FIELDS.map(([field, label, type]) => `
                  <div class="field" ${type === "textarea" ? 'style="grid-column:1/-1"' : ""}>
                    <label class="field__label">${esc(label)}</label>
                    ${type === "textarea"
                      ? `<textarea class="textarea" name="${field}">${esc(s[field])}</textarea>`
                      : `<input class="input" type="${type}" name="${field}" value="${esc(s[field])}">`}
                  </div>`).join("")}
              </div>
              <div class="row" style="justify-content:space-between">
                <button type="submit" class="btn btn--primary">💾 Save changes</button>
                <button type="button" class="btn btn--danger" id="delete-btn">🗑 Delete startup</button>
              </div>
            </form>
          </div>
        </div>`;

      cell.querySelector("#edit-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const form = e.target;
        const changed = {};
        for (const [field] of EDITABLE_FIELDS) {
          const el = form.elements[field];
          let val = el.value;
          if (field === "founded_year") val = val ? Number(val) : null;
          if (String(s[field] ?? "") !== String(val ?? "")) changed[field] = val;
        }
        if (!Object.keys(changed).length) { toast("No changes to save"); return; }
        try {
          await api.editStartup(id, changed);
          toast(`Saved: ${Object.keys(changed).join(", ")}`);
          load();
        } catch (err) {
          toast(`Save failed: ${err.message}`, "error");
        }
      });

      cell.querySelector("#delete-btn").addEventListener("click", async () => {
        const reason = await askReason(`Delete "${s.name}"?`);
        if (!reason) return;
        // Deleting alone lets the next crawl bring it straight back (DZ.S, 14 Oct 2026).
        const block = confirmAction(`Is "${s.name}" NOT a startup (an incubator, a large company, an association…)?\n\nOK = never add it again.\nCancel = just delete it this once.`);
        try {
          await api.deleteStartup(id, block, reason);
          toast(block ? `Deleted "${s.name}" — it won't be added again` : `Deleted "${s.name}"`);
          state.expandedId = null;
          load();
        } catch (err) {
          toast(`Delete failed: ${err.message}`, "error");
        }
      });

      const markOne = async (status) => {
        try {
          await api.editStartup(id, { interest_status: status });
          toast(status ? `Marked ${status.replace("_", " ")}` : "Cleared marking");
          load();
        } catch (err) {
          toast(`Mark failed: ${err.message}`, "error");
        }
      };
      loadHistory(cell, id);
      loadUseCases(cell, id);

      cell.querySelector("#mark-interested-btn").addEventListener("click", () => markOne("interested"));
      cell.querySelector("#mark-not-interested-btn").addEventListener("click", () => markOne("not_interested"));
      cell.querySelector("#mark-clear-btn")?.addEventListener("click", () => markOne(null));

      {
        const btn = cell.querySelector("#web-verify-btn");
        const panel = cell.querySelector("#web-verify-panel");
        const show = (st) => { if (panel.isConnected) renderWebCheck(panel, btn, st); };
        api.webVerifyStatus(id).then((st) => {
          show(st);
          if (isRunning(st.job)) watchWebCheck(id, s.name);
        }).catch(() => {});
        // The worker finished while this drawer is open: show the outcome and
        // the newly filled fields.
        const onDone = (e) => {
          if (!panel.isConnected) { document.removeEventListener("webcheck:done", onDone); return; }
          if (e.detail.id !== id) return;
          document.removeEventListener("webcheck:done", onDone);
          openDetail(cell, id);
        };
        document.addEventListener("webcheck:done", onDone);
        btn.addEventListener("click", async () => {
          btn.disabled = true;
          try {
            const q = await api.webVerifyStartup(id);
            show({ job: { status: q.status }, result: null });
            watchWebCheck(id, s.name);
          } catch (err) {
            btn.disabled = false;
            panel.innerHTML = `<div class="dim" style="font-size:12px">Couldn't start the web check: ${esc(err.message)}</div>`;
          }
        });
      }

      cell.querySelector("#compare-btn").addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        const panel = cell.querySelector("#compare-panel");
        btn.disabled = true;
        btn.textContent = "⚖️ Comparing… (up to a few minutes)";
        panel.innerHTML = `<div class="row" style="gap:8px;padding:8px 0"><span class="spinner"></span><span class="dim" style="font-size:12px">Finding similar startups + AI verdict in progress…</span></div>`;
        try {
          const res = await api.compareStartup(id);
          renderComparePanel(panel, res);
        } catch (err) {
          panel.innerHTML = `<div class="dim" style="font-size:12px">Compare failed: ${esc(err.message)}</div>`;
        } finally {
          btn.disabled = false;
          btn.textContent = "⚖️ Compare similar";
        }
      });
    }

    buildSearchCard();
    load();
    const stopEsc = clearOnEscape(state.selectedIds, () => renderResults());

    // Fetched once per mount, separately from load() — it's the list of
    // distinct sites, not startup results, and rarely changes mid-session.
    api.listCountries().then((res) => {
      state.countries = res;
      buildSearchCard();
    }).catch(() => {});

    api.listSourceSites().then((res) => {
      state.sourceSites = res.sites || [];
      if (state.mode === "keyword") buildSearchCard();
    }).catch(() => { state.sourceSites = []; });

    api.listTheses().then((res) => {
      state.theses = res.theses || [];
      if (state.mode === "keyword") buildSearchCard();
    }).catch(() => { state.theses = []; });

    return () => stopEsc();
  },
};
