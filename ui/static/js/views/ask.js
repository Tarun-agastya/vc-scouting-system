/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Ask HubDrive (Nov 2026, owner)
   Paste a partner's email or a short prompt. HubDrive reads it into needs and
   rules (editable), then searches our own database for each need and judges
   the fit, quoting what we have stored (processing/use_case.py). Both steps
   are worker jobs, so leaving the page never stops them.

   #/ask          a new request, and earlier ones
   #/ask?id=…     one request: its needs, the search, the results
   ══════════════════════════════════════════════════════════════════════════ */

import { api, esc } from "../api.js";
import { navigate, poll, toast, askReason } from "../router.js";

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

const n = (x) => Number(x || 0).toLocaleString();
const place = (c) => [c.city, c.country].filter(Boolean).join(", ");

function ago(iso) {
  if (!iso) return "";
  const d = new Date(iso.endsWith("Z") ? iso : iso + "Z");
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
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
            <span class="field__label">Partner <span class="dim">(optional, internal only)</span></span>
            <input class="input" id="ask-partner" maxlength="200" placeholder="e.g. the partner's company">
          </label>
          <button class="btn btn--primary" id="ask-go">Read the request →</button>
        </div>
        <div class="dim" style="font-size:12px">
          Read by the AI on our own computer. The pasted text is deleted after 90 days; what HubDrive found stays.
        </div>
      </div>
      ${earlierStrip(list)}
    </div>`;
  const text = el.querySelector("#ask-text");
  text.focus();
  el.querySelector("#ask-go").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    if (text.value.trim().length < 3) { text.focus(); return toast("Paste the request first", "error"); }
    btn.disabled = true;
    try {
      const uc = await api.createUseCase({ text: text.value, partner: el.querySelector("#ask-partner").value });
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

function candCard(c) {
  const f = FIT[c.fit] || FIT.weak;
  const why = c.quote
    ? `<span class="dim">Why:</span> <span class="ask__quote">“${esc(c.quote)}”</span>`
    : `<span class="dim">Why:</span> ${esc(c.reason)}`;
  return `
    <div class="ask__cand">
      <div class="row" style="gap:8px;align-items:flex-start">
        <div style="flex:1;min-width:0">
          <a class="ask__cand-name" href="#/browse?q=${encodeURIComponent(c.name)}">${esc(c.name)}</a>
          <span class="dim" style="font-size:12px">${esc(place(c))}${c.founded_year ? ` · ${c.founded_year}` : ""}</span>
        </div>
        <span class="fit ${f.cls}">${f.label}</span>
      </div>
      ${c.usp_line ? `<div class="ask__usp">${esc(c.usp_line)}</div>` : ""}
      <div class="ask__why">${why}</div>
      ${c.quote && c.reason ? `<div class="ask__why dim">${esc(c.reason)}</div>` : ""}
      ${c.website ? `<a class="ask__site" href="${esc(c.website)}" target="_blank" rel="noopener">${esc(c.website.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, ""))}</a>` : ""}
    </div>`;
}

function areaColumn(area) {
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
      ${strong < 3 ? `<div class="ask__thin">Only ${strong} strong ${strong === 1 ? "match" : "matches"} for this need in our database.</div>` : ""}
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

async function mountOne(el, id) {
  let d = null;
  let editing = null;      // a working copy of the breakdown while the needs are editable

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
          <button class="btn btn--danger btn--sm" id="ask-delete">Delete</button>
        </div>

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
          <div class="ask__cols">${d.results.map(areaColumn).join("")}</div>
          <div class="card ask__foot">
            <span class="ask__label">Every “Why”</span>
            quotes what HubDrive has stored about the startup. If it can't back a match up, it isn't marked strong.
            ${leftText ? `<div class="dim" style="margin-top:6px">Left out by the rules: ${esc(leftText)}.</div>` : ""}
          </div>` : ""}

        ${d.text ? `
          <details class="card ask__orig"><summary class="dim">The pasted request</summary>
            <pre>${esc(d.text)}</pre>
            ${!busy ? `<button class="btn btn--sm" id="ask-reread2">Read it again</button>` : ""}
          </details>` : d.text_forgotten ? `<div class="dim" style="font-size:12px">The pasted text was deleted after 90 days.</div>` : ""}
      </div>`;
    wire();
  }

  function wire() {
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
  // Poll only while HubDrive is working on it; typing in the needs is never overwritten.
  return poll(async () => {
    const wasBusy = d && (d.status === "searching" || (d.status === "new" && d.job && ["queued", "running"].includes(d.job.status)));
    if (!wasBusy) return;
    const before = d.status;
    d = await api.useCase(id);
    if (before !== d.status) {
      editing = d.status === "searching" || d.status === "new" ? null : structuredClone(d.breakdown);
      if (d.status === "done") toast("Search finished");
    }
    render();
  }, 3000, { immediate: false });
}

export default {
  title: "Ask HubDrive",
  async mount(el, params = {}) {
    if (params.id) return mountOne(el, params.id);
    return mountNew(el);
  },
};
