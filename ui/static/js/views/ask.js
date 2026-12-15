/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Ask HubDrive (Nov 2026, owner)
   Paste a partner's email or a short prompt. HubDrive reads it into needs and
   rules (editable), then searches our own database for each need and judges
   the fit, quoting what we have stored (processing/use_case.py). Both steps
   are worker jobs, so leaving the page never stops them.

   #/ask                  a new request, and earlier ones
   #/ask?id=…             one request: its needs, the search, the results,
                          and "Look further on the web" per need (U2)
   #/ask?id=…&tab=board   the same request worked like a CRM (U3, U4)
   #/ask?id=…&tab=log     what happened, and every query that left the Mac
   ══════════════════════════════════════════════════════════════════════════ */

import { api, esc } from "../api.js";
import { navigate, poll, toast, askReason } from "../router.js";
import { t, locale } from "../i18n.js";
import { boardHtml, boardItems, wireBoard, timelineText } from "./ask_board.js";

const FIT = {
  strong:   { label: "Strong fit",  cls: "fit--strong" },
  partial:  { label: "Partial fit", cls: "fit--partial" },
  weak:     { label: "Weak fit",    cls: "fit--weak" },
  no:       { label: "No fit",      cls: "fit--weak" },
  unjudged: { label: "Not judged",  cls: "fit--weak" },
};
const REGION = { DACH: "DACH only", EU: "DACH + EU", any: "Any country" };
const LEFT_OUT = {
  "outside DACH": "outside DACH", "outside the EU": "outside the EU", "no country": "no stored country",
  "other country": "in other countries", "too old": "founded too early", "other funding stage": "at other funding stages",
};

const n = (x) => Number(x || 0).toLocaleString(locale);
const place = (c) => [c.city, c.country].filter(Boolean).join(", ");

function ago(iso) {
  if (!iso) return "";
  const d = new Date(iso.endsWith("Z") ? iso : iso + "Z");
  return d.toLocaleDateString(locale, { day: "numeric", month: "short" });
}

/* ── New request + earlier ones ─────────────────────────────────────────── */

function earlierStrip(list) {
  if (!list.length) return "";
  return `
    <div class="card ask__earlier">
      <span class="ask__label">Earlier requests</span>
      <div class="row wrap" style="gap:8px">
        ${list.map((u) => `
          <a class="chip ask__earlier-item" href="#/ask?id=${u.id}" title="${esc(u.areas.join(" · "))}">
            ${u.partner ? `<strong>${esc(u.partner)}</strong> · ` : ""}${esc(u.title || "Request")}
            ${u.status === "done" ? ` · ${n(u.startups)} startups` : u.status === "failed" ? " · failed" : " · …"}
            <span class="dim">· ${ago(u.created_at)}</span>
          </a>`).join("")}
      </div>
    </div>`;
}

async function mountNew(el) {
  let list = [];
  try { list = (await api.useCases()).use_cases; } catch { /* the strip is optional */ }
  el.innerHTML = `
    <div class="stack" style="gap:16px">
      <div class="card stack" style="gap:12px">
        <span class="ask__label">Partner request</span>
        <textarea class="textarea ask__paste" id="ask-text" maxlength="20000"
          placeholder="Paste the email or describe what the partner needs — e.g. “CO₂-armer Beton Startups Schweiz”"></textarea>
        <div class="row wrap" style="gap:10px;align-items:flex-end">
          <label class="stack" style="gap:4px;flex:1;min-width:180px">
            <span class="field__label">Partner * <span class="dim">(internal only — removed before any AI reads the request)</span></span>
            <input class="input" id="ask-partner" maxlength="200" placeholder="e.g. the partner's company">
          </label>
          <label class="row" style="gap:6px;font-size:12px;padding-bottom:9px">
            <input type="checkbox" id="ask-nopartner"> The request names no partner or other company
          </label>
          <button class="btn btn--primary" id="ask-go">Read the request →</button>
        </div>
        <div class="dim" style="font-size:12px">
          Before the AI reads it, the partner, other companies, people's names, emails, phone numbers and addresses are
          replaced or removed, and put back in what HubDrive shows you. The pasted text is deleted after 90 days; what HubDrive found stays.
        </div>
      </div>
      ${earlierStrip(list)}
    </div>`;
  const text = el.querySelector("#ask-text");
  text.focus();
  el.querySelector("#ask-go").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (text.value.trim().length < 3) { text.focus(); return toast("Paste the request first", "error"); }
    const partner = el.querySelector("#ask-partner").value.trim();
    const noPartner = el.querySelector("#ask-nopartner").checked;
    if (!partner && !noPartner) return toast("Enter the partner's name, or tick that the request names none", "error");
    btn.disabled = true;
    try {
      const uc = await api.createUseCase({ text: text.value, partner, no_partner: noPartner && !partner });
      navigate(`#/ask?id=${uc.id}`);
    } catch (err) {
      btn.disabled = false;
      toast(err.message, "error");
    }
  });
}

/* ── One request ────────────────────────────────────────────────────────── */

function needCard(a, i, editable) {
  if (!editable) {
    return `
      <div class="ask__need">
        <div class="ask__need-title">${esc(a.title)}</div>
        <div class="ask__need-sum">${esc(a.summary)}</div>
        <div class="row wrap" style="gap:6px">${a.keywords.slice(0, 6).map((k) => `<span class="chip">${esc(k)}</span>`).join("")}</div>
      </div>`;
  }
  return `
    <div class="ask__need" data-need="${i}">
      <div class="row" style="gap:6px">
        <input class="input ask__need-title-input" data-f="title" value="${esc(a.title)}" maxlength="120" aria-label="Need title">
        <button class="btn btn--ghost btn--sm" data-remove="${i}" title="Remove this need" aria-label="Remove this need">✕</button>
      </div>
      <textarea class="textarea ask__need-sum-input" data-f="summary" maxlength="600" aria-label="What a fitting startup does">${esc(a.summary)}</textarea>
      <label class="stack" style="gap:3px">
        <span class="dim" style="font-size:11px">Search words, comma-separated</span>
        <input class="input" data-f="keywords" value="${esc(a.keywords.join(", "))}">
      </label>
      ${a.industries.length || a.tech_clusters.length ? `
        <div class="dim" style="font-size:11.5px">${esc([...a.industries, ...a.tech_clusters].join(" · "))}</div>` : ""}
    </div>`;
}

function rulesRow(c, editable, leftOut) {
  const unknown = leftOut?.["no country"];
  if (!editable) {
    return `<span class="chip chip--brand">${esc(REGION[c.region] || c.region)}</span>
      ${c.countries.map((x) => `<span class="chip chip--brand">${esc(x)}</span>`).join("")}
      ${c.founded_after ? `<span class="chip chip--brand">Founded ${c.founded_after} or later</span>` : ""}
      ${c.include_unknown_country ? `<span class="chip chip--brand">Incl. no stored country</span>` : ""}`;
  }
  return `
    <select class="select select--sm" id="rule-region" aria-label="Region">
      ${Object.entries(REGION).map(([k, v]) => `<option value="${k}" ${c.region === k ? "selected" : ""}>${v}</option>`).join("")}
    </select>
    <input class="input input--sm" id="rule-countries" style="width:180px" placeholder="Only these countries"
      value="${esc(c.countries.join(", "))}" aria-label="Only these countries">
    <input class="input input--sm" id="rule-year" type="number" min="1990" max="2100" style="width:150px"
      placeholder="Founded after" value="${c.founded_after || ""}" aria-label="Founded in or after">
    <label class="row" style="gap:6px;font-size:12.5px" title="A third of HubDrive's startups have no country stored, so the region rule can't confirm them">
      <input type="checkbox" id="rule-unknown" ${c.include_unknown_country ? "checked" : ""}>
      Include startups with no stored country${unknown ? ` <span class="dim">(${n(unknown)})</span>` : ""}
    </label>`;
}

const host = (u) => (u || "").replace(/^https?:\/\/(www\.)?/, "").replace(/\/.*$/, "");

const money = (usd) => usd >= 1e6 ? `$${(usd / 1e6).toLocaleString(locale, { maximumFractionDigits: 1 })}M`
  : usd >= 1e3 ? `$${Math.round(usd / 1e3).toLocaleString(locale)}k` : `$${n(usd)}`;

/** What we know, so a person can judge the startup without leaving the page. */
function factsRow(c) {
  const facts = [
    place(c),
    c.founded_year ? `Founded ${c.founded_year}` : "",
    c.employee_count ? `Team ${c.employee_count}` : "",
    c.funding_stage ? c.funding_stage : "",
    c.total_funding_usd ? `${money(c.total_funding_usd)} raised` : "",
    c.industry && c.industry !== "Other / Uncategorized" ? c.industry : "",
    c.business_model || "",
  ].filter(Boolean);
  return facts.length ? `<div class="ask__facts">${facts.map((f) => `<span>${esc(f)}</span>`).join("")}</div>` : "";
}

function onePagerAct(c) {
  if (!c.startup_id) return "";
  const op = c.one_pager || {};
  if (op.status === "ready") {
    return `<a class="btn btn--ghost btn--xs" href="${esc(api.onePagerPreviewUrl(op.slug))}" target="_blank" rel="noopener">One-pager ↗</a>`;
  }
  if (op.status === "making") return `<span class="chip chip--xs"><span class="spinner spinner--xs"></span> One-pager being made…</span>`;
  return `<button class="btn btn--ghost btn--xs" data-onepager="${c.startup_id}" data-name="${esc(c.name)}"
            title="Researches the startup and drafts a GT Hub one-pager — about 2–3 minutes">Create one-pager</button>`;
}

function candCard(c) {
  const f = FIT[c.fit] || FIT.weak;
  const name = c.startup_id
    ? `<a class="ask__cand-name" href="#/browse?q=${encodeURIComponent(c.name)}">${esc(c.name)}</a>`
    : `<span class="ask__cand-name">${esc(c.name)}</span>`;
  const worked = c.stage && c.stage !== "found";
  const what = c.short_description || "";
  return `
    <div class="ask__cand">
      <div class="row" style="gap:8px;align-items:flex-start">
        <div style="flex:1;min-width:0">${name}</div>
        <span class="fit ${f.cls}">${f.label}</span>
      </div>
      ${factsRow(c)}
      ${c.origin === "web" || c.is_new ? `
        <div class="row wrap" style="gap:4px">
          ${c.is_new ? `<span class="chip chip--brand chip--xs">New since the last search</span>` : ""}
          ${c.origin === "web" ? `<span class="chip chip--xs">Found on the web</span>` : ""}
          ${c.origin === "web" && c.startup_id ? `<span class="chip chip--xs">Already in HubDrive</span>` : ""}
        </div>` : ""}
      ${what ? `<div class="ask__what" title="${esc(what)}">${esc(what.length > 220 ? `${what.slice(0, 217)}…` : what)}</div>` : ""}
      ${c.usp_line ? `<div class="ask__usp"><span class="dim">Special:</span> ${esc(c.usp_line)}</div>` : ""}
      <div class="ask__why ask__why--${esc(c.fit || "weak")}"><strong>Why ${esc(f.label.toLowerCase())}:</strong> ${esc(c.reason || "—")}</div>
      ${c.quote ? `<div class="ask__why dim">From our data: <span class="ask__quote">“${esc(c.quote)}”</span></div>` : ""}
      ${c.website ? `<a class="ask__site" href="${esc(c.website)}" target="_blank" rel="noopener">${esc(c.website.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, ""))}</a>` : ""}
      ${c.source_url ? `<a class="ask__site" href="${esc(c.source_url)}" target="_blank" rel="noopener">Read on ${esc(host(c.source_url))} ↗</a>` : ""}
      <div class="row wrap ask__acts" style="gap:6px">
        <button class="btn btn--ghost btn--xs" data-pin="${c.id}" aria-pressed="${c.pinned}" title="Top 3">${c.pinned ? "★ Top 3" : "☆ Top 3"}</button>
        ${worked ? `<span class="chip chip--xs">${esc(STAGE[c.stage] || c.stage)}</span>`
                 : `<button class="btn btn--ghost btn--xs" data-shortlist="${c.id}">+ Shortlist</button>`}
        ${onePagerAct(c)}
        ${!c.startup_id ? `<button class="btn btn--ghost btn--xs" data-add="${c.id}" title="Adds it through HubDrive's usual checks">Add to HubDrive</button>` : ""}
      </div>
    </div>`;
}

/* ── Look further on the web (U2) ───────────────────────────────────────── */

const BLOCK = {
  "names the partner or a person from the request": "Blocked · names the partner",
  "a person's name": "Blocked · a person's name",
  "an email address": "Blocked · an email address",
  "a phone number": "Blocked · a phone number",
  "a web address": "Blocked · a web address",
};

function webPanel(d, i, strong, st) {
  const w = d.web[String(i)];
  const job = w?.job;
  const busy = job && ["queued", "running"].includes(job.status);
  if (!w || (!w.queries && !busy)) {
    return strong < 3 || st.webOpen.has(i) ? `
      <div class="ask__web">
        <button class="btn btn--sm" data-web-plan="${i}">Look further on the web</button>
        <div class="dim" style="font-size:12px">HubDrive writes a few searches first and shows them to you. Nothing is sent until you click.</div>
      </div>` : `<button class="btn btn--ghost btn--xs" data-web-open="${i}" style="align-self:flex-start">Look further on the web</button>`;
  }
  if (busy && (w.status === "planning" || !w.queries)) {
    return `<div class="ask__web row" style="gap:8px"><span class="spinner"></span> Writing searches on our own computer…</div>`;
  }
  if (busy) {
    const p = job.progress || {};
    const text = p.step === "reading" ? `Reading page ${p.page} of ${p.pages}`
      : p.step === "judging" ? `Judging ${p.judged} of ${p.total} finds` : `Searching (${p.queries_sent || 0} sent)`;
    return `<div class="ask__web row" style="gap:8px"><span class="spinner"></span> ${text}…</div>`;
  }
  const editing = st.webEdit.has(i);
  const allowed = w.queries.filter((q) => q.ok).length;
  const credit = st.credits;
  return `
    <div class="ask__web stack" style="gap:8px">
      <div class="row" style="justify-content:space-between;gap:8px">
        <span class="ask__label">Web searches</span>
        ${w.searched_at ? `<span class="dim" style="font-size:12px">searched ${ago(w.searched_at)} · ${n(w.found)} found on ${n(w.pages)} pages</span>` : ""}
      </div>
      ${editing ? `
        <textarea class="textarea" data-web-text="${i}" style="min-height:110px;font-size:12.5px"
          aria-label="One search per line">${esc(w.queries.map((q) => q.q).join("\n"))}</textarea>
        <div class="row" style="gap:6px"><button class="btn btn--sm" data-web-save="${i}">Check and save</button>
          <button class="btn btn--ghost btn--sm" data-web-cancel="${i}">Cancel</button></div>` : `
        <ul class="ask__queries">
          ${w.queries.map((q) => `<li class="${q.ok ? "" : "is-blocked"}">
            <span class="ask__q">${esc(q.q)}</span>
            ${q.ok ? "" : q.reasons.map((r) => `<span class="chip chip--danger chip--xs">${esc(BLOCK[r] || `Blocked · ${r}`)}</span>`).join(" ")}
          </li>`).join("")}
        </ul>
        <div class="dim" style="font-size:12px">Only these searches leave our computer — never the email, the partner's name or anything from our database.
          Free search goes through our own SearXNG (to Bing and DuckDuckGo, no account, no cookies).</div>
        ${w.error ? `<div class="ask__error-text">${esc(w.error)}</div>` : ""}
        <div class="row wrap" style="gap:6px">
          <button class="btn btn--primary btn--sm" data-web-search="${i}" ${allowed ? "" : "disabled"}>Search (free) · ${allowed}</button>
          <button class="btn btn--sm" data-web-paid="${i}" ${allowed ? "" : "disabled"}
            title="Exa, Tavily or Serper — US services; uses the same searches">Deeper paid search · asks first</button>
          <button class="btn btn--ghost btn--sm" data-web-edit="${i}">Edit searches</button>
          <button class="btn btn--ghost btn--sm" data-web-plan="${i}">Write new ones</button>
        </div>
        ${credit ? `<div class="dim" style="font-size:11.5px">${esc(credit)}</div>` : ""}`}
    </div>`;
}

const STAGE = { found: "Found", shortlisted: "Shortlisted", contacted: "Contacted", replied: "Replied",
                meeting: "Meeting", presented: "Presented to partner", won: "Won", declined: "Declined" };

function areaColumn(area, i, d, st) {
  const by = (fits) => area.candidates.filter((c) => fits.includes(c.fit));
  const shown = by(["strong", "partial"]);
  const weak = by(["weak", "unjudged"]);
  const no = by(["no"]);
  const strong = by(["strong"]).length;
  return `
    <section class="ask__col">
      <div class="row" style="justify-content:space-between;align-items:baseline;gap:8px">
        <h3 class="ask__col-title">${esc(area.title)}</h3>
        <span class="dim" style="font-size:12px;white-space:nowrap">${shown.length} found</span>
      </div>
      ${shown.map(candCard).join("") || `<div class="ask__cand dim">No strong or partial fit in our database.</div>`}
      ${strong < 3 ? `<div class="ask__thin">Only ${strong} strong ${strong === 1 ? "match" : "matches"} for this need${area.candidates.some((c) => c.origin === "web") ? "" : " in our database"}.</div>` : ""}
      ${webPanel(d, i, strong, st)}
      ${weak.length ? `
        <details class="ask__more">
          <summary><span>+ ${weak.length} more</span><span class="fit fit--weak">Weak fit</span></summary>
          ${weak.map(candCard).join("")}
        </details>` : ""}
      ${no.length ? `
        <details class="ask__more">
          <summary><span class="dim">${no.length} checked, not a fit</span></summary>
          ${no.map(candCard).join("")}
        </details>` : ""}
    </section>`;
}

/** ★ Top 3 startups in HubDrive that have no one-pager yet (at most 5 — one batch). */
function topWithoutPage(d) {
  const seen = new Set();
  return d.results.flatMap((a) => a.candidates)
    .filter((c) => c.pinned && c.startup_id && (c.one_pager?.status || "none") === "none")
    .filter((c) => !seen.has(c.startup_id) && seen.add(c.startup_id))
    .slice(0, 5);
}

function listText(d) {
  // The colleague's format: "Name / website | what makes it special".
  const out = [];
  for (const a of d.results) {
    const rows = a.candidates.filter((c) => c.fit === "strong" || c.fit === "partial");
    if (!rows.length) continue;
    out.push(a.title, "");
    for (const c of rows) {
      out.push(`${c.name}${c.website ? ` / ${c.website}` : ""} | ${c.usp_line || c.short_description || ""} [${FIT[c.fit].label.toLowerCase()}]`);
    }
    out.push("");
  }
  return out.join("\n").trim();
}

async function mountOne(el, id, tab = "results") {
  let d = null;
  let editing = null;      // a working copy of the breakdown while the needs are editable
  let events = null;
  const st = { need: "all", open: null, webOpen: new Set(), webEdit: new Set(), credits: "" };
  api.searchCredits().then((c) => {
    const left = Object.entries(c.providers || {}).filter(([, v]) => v && v.configured && v.ok !== false)
      .map(([k, v]) => `${k} ${v.left_searches ?? v.left ?? "?"} searches left`);
    st.credits = left.length ? `Paid credit: ${left.join(" · ")}` : "";
  }).catch(() => {});

  const setTab = (t) => { tab = t; history.replaceState(null, "", `#/ask?id=${id}${t === "results" ? "" : `&tab=${t}`}`); render(); };
  const busyAny = () => d && (d.status === "searching"
    || (d.status === "new" && d.job && ["queued", "running"].includes(d.job.status))
    || Object.values(d.web || {}).some((w) => w.job && ["queued", "running"].includes(w.job.status))
    || (d.contact_job && ["queued", "running"].includes(d.contact_job.status))
    || d.results.some((a) => a.candidates.some((c) => c.one_pager?.status === "making")));

  async function load() {
    d = await api.useCase(id);
    if (!editing && d.status !== "searching" && d.status !== "new") editing = structuredClone(d.breakdown);
    render();
  }

  function readEdits() {
    if (!editing) return;
    el.querySelectorAll("[data-need]").forEach((card) => {
      const a = editing.areas[Number(card.dataset.need)];
      a.title = card.querySelector('[data-f="title"]').value.trim();
      a.summary = card.querySelector('[data-f="summary"]').value.trim();
      a.keywords = card.querySelector('[data-f="keywords"]').value.split(",").map((s) => s.trim()).filter(Boolean);
    });
    const c = editing.criteria;
    const region = el.querySelector("#rule-region");
    if (region) {
      c.region = region.value;
      c.countries = el.querySelector("#rule-countries").value.split(",").map((s) => s.trim()).filter(Boolean);
      c.founded_after = Number(el.querySelector("#rule-year").value) || 0;
      c.include_unknown_country = el.querySelector("#rule-unknown").checked;
    }
  }

  function render() {
    const busy = d.job && ["queued", "running"].includes(d.job.status);
    const reading = d.status === "new" && busy;
    const searching = d.status === "searching";
    const editable = !reading && !searching && editing && editing.areas.length;
    const bd = editable ? editing : d.breakdown;
    const p = d.job?.progress || {};
    const left = d.last_search?.left_out || {};
    const leftText = Object.entries(left).filter(([, v]) => v).map(([k, v]) => `${n(v)} ${LEFT_OUT[k] || k}`).join(", ");
    const hasResults = d.results.some((a) => a.candidates.length);
    const onBoard = boardItems(d).length;
    const topNoPage = topWithoutPage(d);
    if (!hasResults && tab !== "results") tab = "results";

    el.innerHTML = `
      <div class="stack" style="gap:16px">
        <div class="row wrap" style="gap:10px;align-items:center">
          <a class="btn btn--ghost btn--sm" href="#/ask">← New request</a>
          <div style="flex:1;min-width:200px">
            <div class="ask__title">${d.partner ? `${esc(d.partner)} · ` : ""}${esc(d.title || "Reading the request…")}</div>
            <div class="dim" style="font-size:12px">by ${esc(d.created_by)} · ${ago(d.created_at)}
              ${d.searched_at ? ` · searched ${ago(d.searched_at)}` : ""}</div>
          </div>
          ${hasResults ? `<button class="btn btn--sm" id="ask-copy">Copy list</button>` : ""}
          ${topNoPage.length ? `<button class="btn btn--sm" id="ask-top-pages"
              title="Drafts a GT Hub one-pager for each ★ Top 3 startup that has none yet">Create one-pagers for Top 3 (${topNoPage.length})</button>` : ""}
          <button class="btn btn--danger btn--sm" id="ask-delete">Delete</button>
        </div>
        ${hasResults ? `
          <div class="tabs" role="tablist">
            ${[["results", "Results"], ["board", `Board · ${onBoard}`], ["log", "History"]].map(([k, label]) =>
              `<button class="tab ${tab === k ? "is-active" : ""}" role="tab" aria-selected="${tab === k}" data-tab="${k}">${label}</button>`).join("")}
          </div>` : ""}
        ${tab === "board" ? `<div id="ask-board">${boardHtml(d, st)}</div>` : ""}
        ${tab === "log" ? `<div class="card stack" style="gap:6px" id="ask-log">${events ? logHtml(events) : `<span class="dim">Loading…</span>`}</div>` : ""}
        ${tab !== "results" ? "" : `

        ${d.error ? `<div class="card ask__error">${esc(d.error)}
            ${d.text ? `<button class="btn btn--sm" id="ask-reread" style="margin-left:8px">Read it again</button>` : ""}</div>` : ""}

        ${reading ? `
          <div class="card row" style="gap:12px"><span class="spinner"></span>
            <div><strong>Reading the request…</strong>
            <div class="dim" style="font-size:12.5px">The AI on our own computer is working out the needs. About a minute; you can leave this page.</div></div>
          </div>` : ""}

        ${bd && bd.areas.length ? `
          <div class="card stack" style="gap:12px">
            <div class="row wrap" style="justify-content:space-between;gap:8px">
              <span class="ask__label">HubDrive understood ${bd.areas.length} ${bd.areas.length === 1 ? "need" : "needs"}</span>
              ${editable ? `<span class="dim" style="font-size:12px">Edit or remove any of them, then search</span>` : ""}
            </div>
            <div class="ask__needs">${bd.areas.map((a, i) => needCard(a, i, editable)).join("")}</div>
            <div class="row wrap" style="gap:10px;align-items:center">
              <span class="ask__label">Rules</span>
              ${rulesRow(bd.criteria, editable, left)}
              <span style="flex:1"></span>
              ${editable ? `<button class="btn btn--primary" id="ask-search">${hasResults ? "Search again" : "Search our startups"} →</button>` : ""}
            </div>
          </div>` : ""}

        ${searching ? `
          <div class="card stack" style="gap:8px">
            <div class="row" style="gap:10px"><span class="spinner"></span>
              <strong>${p.total ? `Judging ${n(p.judged)} of ${n(p.total)} candidates` : "Searching our database…"}</strong>
              ${p.area ? `<span class="dim">· ${esc(p.area)}</span>` : ""}
              <span style="flex:1"></span>
              <button class="btn btn--sm" id="ask-stop">Stop</button>
            </div>
            ${p.total ? `<div class="ask__bar"><span style="width:${Math.round(100 * (p.judged || 0) / p.total)}%"></span></div>` : ""}
            <div class="dim" style="font-size:12.5px">${p.pool ? `${n(p.pool)} startups pass the rules. ` : ""}Takes a few minutes; it runs on its own, so you can leave this page.</div>
          </div>` : ""}

        ${hasResults && !searching ? `
          <div class="ask__cols">${d.results.map((a, i) => areaColumn(a, i, d, st)).join("")}</div>
          <div class="card ask__foot">
            <span class="ask__label">Every “Why”</span>
            says in one line how the startup's product meets this need, or what is missing, judged from what HubDrive has stored. If the stored text can't back a match up, it isn't marked strong.
            ${leftText ? `<div class="dim" style="margin-top:6px">Left out by the rules: ${esc(leftText)}.</div>` : ""}
          </div>` : ""}

        ${d.text ? `
          <details class="card ask__orig"><summary class="dim">The pasted request</summary>
            <pre>${esc(d.text)}</pre>
            ${!busy ? `<button class="btn btn--sm" id="ask-reread2">Read it again</button>` : ""}
          </details>` : d.text_forgotten ? `<div class="dim" style="font-size:12px">The pasted text was deleted after 90 days.</div>` : ""}
        `}
      </div>`;
    wire();
  }

  function logHtml(list) {
    const label = (k) => STAGE[k] || k;
    return list.length ? list.map((e) => `
      <div class="row ask__log" style="gap:10px;align-items:baseline">
        <span class="dim mono" style="font-size:11.5px;flex:none">${new Date(e.at + "Z").toLocaleString(locale, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}</span>
        <span style="flex:1;min-width:0">${esc(timelineText(e, label))}</span>
        <span class="dim" style="font-size:12px;flex:none">${esc(e.by || "")}</span>
      </div>`).join("") : `<span class="dim">Nothing yet.</span>`;
  }

  function wire() {
    el.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", async () => {
      setTab(b.dataset.tab);
      if (b.dataset.tab === "log") {
        try { events = (await api.useCaseEvents(id)).events; } catch (err) { events = []; toast(err.message, "error"); }
        if (tab === "log") render();
      }
    }));
    if (tab === "board") {
      wireBoard(el, d, st, { set: (x) => { d = x; render(); }, render });
    }
    const act = async (fn, okMsg) => {
      try { d = await fn(); if (okMsg) toast(okMsg); render(); } catch (err) { toast(err.message, "error"); }
    };
    el.querySelectorAll("[data-pin]").forEach((b) => b.addEventListener("click", () =>
      act(() => api.editCandidate(id, b.dataset.pin, { pinned: b.getAttribute("aria-pressed") !== "true" }))));
    const makePages = async (ids, names, btn) => {
      if (btn) btn.disabled = true;
      try {
        await api.createOnePagersFromDb({ startup_ids: ids, draft_lang: "de", paid_search: false });
        toast(ids.length === 1 ? `Creating the one-pager for ${names[0]} — about 2–3 minutes`
                               : `Creating ${ids.length} one-pagers — about 2–3 minutes each`);
        d = await api.useCase(id); render();
      } catch (err) { toast(err.message, "error"); if (btn) btn.disabled = false; }
    };
    el.querySelectorAll("[data-onepager]").forEach((b) => b.addEventListener("click", () =>
      makePages([b.dataset.onepager], [b.dataset.name], b)));
    el.querySelector("#ask-top-pages")?.addEventListener("click", (e) => {
      const top = topWithoutPage(d);
      makePages(top.map((c) => c.startup_id), top.map((c) => c.name), e.currentTarget);
    });
    el.querySelectorAll("[data-shortlist]").forEach((b) => b.addEventListener("click", () =>
      act(() => api.editCandidate(id, b.dataset.shortlist, { stage: "shortlisted" }), "Shortlisted — see the Board")));
    el.querySelectorAll(".ask__cols [data-add]").forEach((b) => b.addEventListener("click", () => {
      b.disabled = true;
      act(() => api.addWebFind(id, b.dataset.add), "Added to HubDrive");
    }));
    el.querySelectorAll("[data-web-open]").forEach((b) => b.addEventListener("click", () => { st.webOpen.add(Number(b.dataset.webOpen)); render(); }));
    el.querySelectorAll("[data-web-plan]").forEach((b) => b.addEventListener("click", () => {
      b.disabled = true;
      act(() => api.planWeb(id, b.dataset.webPlan));
    }));
    el.querySelectorAll("[data-web-edit]").forEach((b) => b.addEventListener("click", () => { st.webEdit.add(Number(b.dataset.webEdit)); render(); }));
    el.querySelectorAll("[data-web-cancel]").forEach((b) => b.addEventListener("click", () => { st.webEdit.delete(Number(b.dataset.webCancel)); render(); }));
    el.querySelectorAll("[data-web-save]").forEach((b) => b.addEventListener("click", () => {
      const i = Number(b.dataset.webSave);
      const qs = el.querySelector(`[data-web-text="${i}"]`).value.split("\n").map((x) => x.trim()).filter(Boolean);
      st.webEdit.delete(i);
      act(() => api.editWebQueries(id, i, qs), "Checked and saved");
    }));
    el.querySelectorAll("[data-web-search]").forEach((b) => b.addEventListener("click", () => {
      b.disabled = true;
      act(() => api.searchWeb(id, b.dataset.webSearch, false), "Searching the web — runs on its own");
    }));
    el.querySelectorAll("[data-web-paid]").forEach((b) => b.addEventListener("click", () => {
      const w = d.web[b.dataset.webPaid];
      const qs = w.queries.filter((q) => q.ok).map((q) => `• ${q.q}`).join("\n");
      if (!window.confirm(t(`Send these ${w.queries.filter((q) => q.ok).length} searches to paid US services (Exa, Tavily or Serper)?\n\n${qs}\n\n${st.credits || ""}`))) return;
      b.disabled = true;
      act(() => api.searchWeb(id, b.dataset.webPaid, true), "Paid search started");
    }));
    el.querySelectorAll("[data-remove]").forEach((b) => b.addEventListener("click", () => {
      readEdits();
      if (editing.areas.length <= 1) return toast("Keep at least one need", "error");
      editing.areas.splice(Number(b.dataset.remove), 1);
      render();
    }));
    el.querySelector("#ask-search")?.addEventListener("click", async (e) => {
      readEdits();
      if (editing.areas.some((a) => !a.title || !a.summary)) return toast("Every need needs a title and a description", "error");
      e.currentTarget.disabled = true;
      try {
        await api.editUseCase(id, { breakdown: editing });
        d = await api.searchUseCase(id);
        editing = null;
        render();
      } catch (err) {
        e.currentTarget.disabled = false;
        toast(err.message, "error");
      }
    });
    el.querySelector("#ask-stop")?.addEventListener("click", async () => {
      try { d = await api.stopUseCase(id); toast("Stopping after the current batch"); } catch (err) { toast(err.message, "error"); }
    });
    for (const sel of ["#ask-reread", "#ask-reread2"]) {
      el.querySelector(sel)?.addEventListener("click", async () => {
        try { editing = null; d = await api.rereadUseCase(id); render(); } catch (err) { toast(err.message, "error"); }
      });
    }
    el.querySelector("#ask-copy")?.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(listText(d)); toast("List copied — strong and partial fits"); }
      catch { toast("Couldn't copy — your browser blocked the clipboard", "error"); }
    });
    el.querySelector("#ask-delete")?.addEventListener("click", async () => {
      const reason = await askReason(`“${d.title || "This request"}” and its results go to the Trash for 30 days.`,
        { suggestions: ["Test request", "Duplicate request", "Partner withdrew the request"] });
      if (!reason) return;
      try { await api.deleteUseCase(id, reason); toast("Moved to the Trash"); navigate("#/ask"); }
      catch (err) { toast(err.message, "error"); }
    });
  }

  await load();
  // Poll only while HubDrive is working on it; typing in the needs or a
  // board note is never overwritten — the page re-renders only on a change.
  return poll(async () => {
    if (!busyAny()) return;
    const before = d.status;
    d = await api.useCase(id);
    if (before !== d.status) {
      editing = d.status === "searching" || d.status === "new" ? null : structuredClone(d.breakdown);
      if (d.status === "done") toast("Search finished");
    }
    const typing = el.querySelector("[data-edit] textarea:focus, [data-edit] input:focus, [data-web-text]:focus");
    if (!typing) render();
  }, 3000, { immediate: false });
}

export default {
  title: "Ask HubDrive",
  async mount(el, params = {}) {
    if (params.id) return mountOne(el, params.id, params.tab || "results");
    return mountNew(el);
  },
};
