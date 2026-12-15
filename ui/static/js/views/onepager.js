/* ══════════════════════════════════════════════════════════════════════════
   ONE-PAGER — generate a GT Hub one-pager draft from a pitch deck.

   Upload a .pdf or .pptx, get a populated draft in BOTH languages, preview
   either one, download the editable PowerPoint. German is the final version
   that gets exported, so it is drafted straight from the deck and is the
   default everywhere; English is translated from it. The heavy lifting runs
   in a SEPARATE PROCESS on the server (see api/routes/onepager.py) —
   deliberately, so a generator failure can never take the dashboard or the
   scouting pipeline with it.

   Nothing here auto-approves anything: a draft always lands with an
   open-questions list, and that list is the most important thing on screen.
   ══════════════════════════════════════════════════════════════════════════ */

import { api, fmt, esc } from "../api.js";
import { toast, confirmAction, askReason, poll } from "../router.js";
import { wireSelection, clearOnEscape } from "../selection.js";

const LANGS = ["de", "en"];
const FINAL = "de";
const LANG_NAME = { de: "Deutsch", en: "English" };
const LANG_SHORT = { de: "DE", en: "EN" };
const FRAME_W = 1328, FRAME_H = 768;   // render.py's 1280x720 slide + 24px margin

/* "Your input": exact values + a free-text box for extra facts and
   instructions. Shared by the create form and the regenerate panel. Whatever
   is entered here beats the deck, the website and the web search, and the
   model is told to follow the instructions (without inventing facts). */
const NOTES_PLACEHOLDER =
  "Facts the deck doesn't have, and instructions for the text. For example:\n" +
  "• Team: 12 people, 8 of them engineers.\n" +
  "• Pilot with Siemens Energy signed in May 2026 — mention it under customers.\n" +
  "• Emphasise the licensing model; don't mention the planned funding round.";

function inputFieldsHTML(prefix, v = {}) {
  return `
    <div class="row wrap" style="gap:10px">
      <input class="input" id="${prefix}-location" placeholder="Location" value="${esc(v.location || "")}" style="max-width:180px">
      <input class="input" id="${prefix}-founded" placeholder="Founded (year)" value="${esc(v.founded || "")}" style="max-width:140px">
      <input class="input" id="${prefix}-team" placeholder="Team size (e.g. 12 or ca. 10)" value="${esc(v.team_size || "")}" style="max-width:200px">
      <label class="row" style="gap:6px;font-size:12px" title="Used instead of the logo found on the website">
        Logo <input class="input" type="file" id="${prefix}-logo" accept=".png,.jpg,.jpeg,.svg,.webp" style="max-width:230px">
      </label>
    </div>
    <textarea class="input" id="${prefix}-notes" rows="4" placeholder="${esc(NOTES_PLACEHOLDER)}"
              style="width:100%;resize:vertical;font:inherit;font-size:13px;line-height:1.45">${esc(v.notes || "")}</textarea>`;
}

/* "Does this deck hold sensitive data?" — asked for every deck before any of
   it goes to the company GPT (owner, 9 Dec 2026). The chosen parts become
   placeholders on the Mac and are put back into the draft afterwards
   (templates/one_pager/sanitize.py). Nothing is preselected on purpose. */
function sensitiveHTML(prefix) {
  return `
    <fieldset class="stack op-sens" id="${prefix}-sens" style="gap:6px;border:1px solid var(--border);border-radius:8px;padding:8px 12px;margin:0">
      <div style="font-size:12px;font-weight:600">Does this deck hold sensitive data? *
        <span class="dim" style="font-weight:400">— asked for every deck, before anything goes to the company GPT</span></div>
      <div class="row wrap" style="gap:16px;font-size:13px">
        <label class="row" style="gap:6px"><input type="radio" name="${prefix}-sens" value="none"> Nothing sensitive</label>
        <label class="row" style="gap:6px"><input type="radio" name="${prefix}-sens" value="remove"> Yes — remove before sending:</label>
      </div>
      <div class="stack" id="${prefix}-sens-what" style="gap:6px;display:none">
        <div class="row wrap" style="gap:14px;font-size:12px">
          <label class="row" style="gap:6px"><input type="checkbox" id="${prefix}-sens-people"> People's names</label>
          <label class="row" style="gap:6px"><input type="checkbox" id="${prefix}-sens-figures"> Figures (every number)</label>
          <label class="row" style="gap:6px"><input type="checkbox" id="${prefix}-sens-companies"> Other companies' names (customers, partners, investors)</label>
        </div>
        <input class="input" id="${prefix}-sens-other" placeholder="Anything else? Type the exact words or numbers, separated by commas — e.g. 12 Mio. €, Bechtle, Series A" style="width:100%">
      </div>
      <div class="dim" style="font-size:11.5px">What you mark is replaced by placeholders on this Mac and put back into your draft afterwards — the company GPT never sees it.
        Emails, phone numbers and addresses are always removed. Deck pictures with text, figures or people are never shown to it.</div>
    </fieldset>`;
}

function wireSensitive(root, prefix) {
  const what = root.querySelector(`#${prefix}-sens-what`);
  root.querySelectorAll(`input[name="${prefix}-sens"]`).forEach((r) => r.addEventListener("change", () => {
    if (what) what.style.display = r.value === "remove" && r.checked ? "" : "none";
  }));
}

/* "none", a JSON choice, or {error} when the answer is missing. */
function readSensitive(root, prefix) {
  const picked = root.querySelector(`input[name="${prefix}-sens"]:checked`);
  if (!picked) return { error: "Say whether the deck holds sensitive data" };
  if (picked.value === "none") return { value: "none" };
  const box = (id) => !!root.querySelector(`#${prefix}-sens-${id}`)?.checked;
  const choice = { people: box("people"), figures: box("figures"), companies: box("companies"),
                   other: (root.querySelector(`#${prefix}-sens-other`)?.value || "").trim() };
  if (!choice.people && !choice.figures && !choice.companies && !choice.other) {
    return { error: "Tick what to remove, or say it in the box" };
  }
  return { value: JSON.stringify(choice) };
}

function readInputFields(root, prefix) {
  const val = (id) => (root.querySelector(`#${prefix}-${id}`)?.value || "").trim();
  return {
    location: val("location"), founded: val("founded"), teamSize: val("team"),
    notes: val("notes"), logo: root.querySelector(`#${prefix}-logo`)?.files?.[0] || null,
  };
}

export default {
  title: "One-Pager",

  async mount(el) {
    const state = { drafts: [], selected: null, lang: FINAL, busy: false,
                    picked: new Map(), sites: new Map(), ticked: new Set(), maxBatch: 5, batchRunning: false, lastBatchId: null };

    el.innerHTML = `
      <div class="stack">
        <div class="card" id="op-db"></div>
        <div class="card" id="op-form"></div>
        <div class="card" id="op-log" style="display:none"></div>
        <div class="card" id="op-list"></div>
        <div id="op-preview"></div>
      </div>`;

    const dbCard = el.querySelector("#op-db");
    const formCard = el.querySelector("#op-form");
    const logCard = el.querySelector("#op-log");
    const listCard = el.querySelector("#op-list");
    const previewEl = el.querySelector("#op-preview");

    /* ── From the HubDrive database ───────────────────────────────────── */
    /* No deck: the record is a lead, and the tool researches what a one-pager
       needs (website + Impressum, the source article, targeted searches for
       whatever is missing). One startup at a time, holding the same GPU lock
       as ingestion; at most state.maxBatch per batch. */
    function buildDbCard() {
      dbCard.innerHTML = `
        <div class="card__head">
          <span class="card__title">Create from the HubDrive database</span>
          <span class="card__hint" style="margin-left:auto">no pitch deck needed · up to <span id="db-max">${state.maxBatch}</span> startups per batch</span>
        </div>
        <div class="stack" style="gap:10px">
          <input class="input" id="db-q" placeholder="Search startups by name…" autocomplete="off" style="max-width:360px">
          <div id="db-results"></div>
          <div id="db-picked"></div>
          <div class="row wrap" style="gap:14px;align-items:center">
            <label class="row" style="gap:6px;font-size:12px">
              Write first in
              <select class="input" id="db-lang" style="width:auto;padding:2px 6px">
                <option value="de" selected>Deutsch (final version)</option>
                <option value="en">English</option>
              </select>
            </label>
            <label class="row" style="gap:6px;font-size:12px"><input type="checkbox" id="db-web" checked> Search the web</label>
            <label class="row" style="gap:6px;font-size:12px"><input type="checkbox" id="db-paid" checked> allow paid searches (Tavily)</label>
            <label class="row" style="gap:6px;font-size:12px"><input type="checkbox" id="db-force"> overwrite existing one-pagers</label>
            <span class="grow"></span>
            <button class="btn btn--primary" id="db-go" disabled>Create one-pagers</button>
          </div>
          <div class="dim" style="font-size:12px">
            The database record is only a starting point — it can be thin or wrong. For each startup the
            tool finds the company's own website (from the record, the source article or a search),
            reads its about, product, team and Impressum pages, then searches only for what a one-pager
            still lacks (figures, customers, competitors, business model, founding year, team size) —
            up to 4 searches each, free sources and cache first. Anything still missing is listed for you.
            About 2 minutes per startup, one at a time; a batch waits its turn if ingestion is using the GPU.
          </div>
          <div id="db-progress"></div>
        </div>`;

      const q = dbCard.querySelector("#db-q");
      let timer = null;
      q.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(() => searchDb(q.value.trim()), 250);
      });
      dbCard.querySelector("#db-web").addEventListener("change", (e) => {
        dbCard.querySelector("#db-paid").disabled = !e.target.checked;
      });
      dbCard.querySelector("#db-go").addEventListener("click", startBatch);
      renderPicked();
    }

    async function searchDb(term) {
      const box = dbCard.querySelector("#db-results");
      if (term.length < 2) { box.innerHTML = ""; return; }
      let res;
      try { res = await api.listStartups({ q: term, limit: 8, sort: "name" }); }
      catch (err) { box.innerHTML = `<div class="dim" style="font-size:12px">${esc(err.message)}</div>`; return; }
      const rows = res.startups || [];
      if (!rows.length) { box.innerHTML = `<div class="dim" style="font-size:12px">No startup matches “${esc(term)}”.</div>`; return; }
      box.innerHTML = `<div class="stack" style="gap:2px;max-width:640px">${rows.map((r) => `
          <label class="row" style="gap:8px;font-size:13px;padding:3px 6px;border-radius:6px;cursor:pointer">
            <input type="checkbox" data-pick="${esc(r.id)}" data-name="${esc(r.name)}" data-site="${esc(r.website || "")}" ${state.picked.has(r.id) ? "checked" : ""}>
            <strong>${esc(r.name)}</strong>
            <span class="dim">${esc([r.city, r.country].filter(Boolean).join(", ") || "—")} · ${esc(r.industry || "no industry")}</span>
          </label>`).join("")}</div>`;
      box.querySelectorAll("[data-pick]").forEach((cb) => cb.addEventListener("change", () => {
        if (cb.checked) {
          if (state.picked.size >= state.maxBatch) {
            cb.checked = false;
            toast(`At most ${state.maxBatch} startups per batch — each takes about 2 minutes of the machine's GPU`, "error");
            return;
          }
          state.picked.set(cb.dataset.pick, cb.dataset.name);
          if (!state.sites.has(cb.dataset.pick)) state.sites.set(cb.dataset.pick, { orig: cb.dataset.site, value: cb.dataset.site });
        } else {
          state.picked.delete(cb.dataset.pick);
        }
        renderPicked();
      }));
    }

    function renderPicked() {
      const box = dbCard.querySelector("#db-picked");
      const n = state.picked.size;
      box.innerHTML = n ? `<div class="row wrap" style="gap:6px;align-items:center">
          <span style="font-size:12px;font-weight:600">Selected ${n} of ${state.maxBatch}:</span>
          ${[...state.picked].map(([id, name]) => `<span class="chip">${esc(name)}
             <button class="btn btn--ghost btn--sm" data-unpick="${esc(id)}" title="Remove" style="padding:0 4px;margin-left:2px">×</button></span>`).join("")}
        </div>
        <div class="stack" style="gap:4px;margin-top:6px;max-width:640px">
          ${[...state.picked].map(([id, name]) => {
            const site = state.sites.get(id) || { orig: "", value: "" };
            return `<label class="row" style="gap:8px;font-size:12px;align-items:center">
              <span style="min-width:120px;font-weight:600">${esc(name)}</span>
              <input class="input" data-site="${esc(id)}" value="${esc(site.value)}" style="flex:1;max-width:340px"
                     placeholder="${site.orig ? "Website" : "Website — none on record, add it if you know it"}"
                     title="Used to read the company's own pages and find its logo. Saved on the database record too.">
              ${site.orig ? "" : `<span class="chip chip--warning" title="Without a website the tool has to guess one from a web search; common names often match the wrong company">no website on record</span>`}
            </label>`;
          }).join("")}
        </div>` : "";
      box.querySelectorAll("[data-site]").forEach((inp) => inp.addEventListener("input", () => {
        const cur = state.sites.get(inp.dataset.site) || { orig: "", value: "" };
        state.sites.set(inp.dataset.site, { ...cur, value: inp.value });
      }));
      box.querySelectorAll("[data-unpick]").forEach((b) => b.addEventListener("click", () => {
        state.picked.delete(b.dataset.unpick);
        renderPicked();
        dbCard.querySelectorAll(`[data-pick="${b.dataset.unpick}"]`).forEach((cb) => { cb.checked = false; });
      }));
      const go = dbCard.querySelector("#db-go");
      go.disabled = !n || state.batchRunning;
      go.textContent = state.batchRunning ? "Batch running…" : `Create ${n || ""} one-pager${n === 1 ? "" : "s"}`.replace("  ", " ");
    }

    async function startBatch() {
      if (!state.picked.size || state.batchRunning) return;
      const body = {
        startup_ids: [...state.picked.keys()],
        draft_lang: dbCard.querySelector("#db-lang").value,
        web_search: dbCard.querySelector("#db-web").checked,
        paid_search: dbCard.querySelector("#db-paid").checked,
        force: dbCard.querySelector("#db-force").checked,
        websites: Object.fromEntries([...state.picked.keys()]
          .map((id) => [id, (state.sites.get(id)?.value || "").trim()])
          .filter(([id, v]) => v && v !== (state.sites.get(id)?.orig || ""))),
      };
      try {
        const res = await api.createOnePagersFromDb(body);
        state.picked.clear();
        state.sites.clear();
        dbCard.querySelector("#db-results").innerHTML = "";
        dbCard.querySelector("#db-q").value = "";
        showBatch(res);
        toast(`Started: ${res.batch.items.length} one-pager${res.batch.items.length === 1 ? "" : "s"}`);
      } catch (err) {
        toast(err.message, "error");
      }
    }

    const STATUS = {
      queued: ["queued", ""], waiting: ["waiting for GPU", "chip--warning"], running: ["working…", "chip--brand"],
      done: ["done", "chip--brand"], failed: ["failed", "chip--danger"], skipped: ["skipped", "chip--warning"],
    };

    function showBatch(res) {
      if (res && res.max_batch) {
        state.maxBatch = res.max_batch;
        const m = dbCard.querySelector("#db-max");
        if (m) m.textContent = res.max_batch;
      }
      const b = res && res.batch;
      const firstLook = !state.batchSeen;       // the poll's first answer after opening the page
      state.batchSeen = true;
      const box = dbCard.querySelector("#db-progress");
      const wasRunning = state.batchRunning;
      state.batchRunning = !!(b && !b.finished_at);
      renderPicked();
      if (!b) { box.innerHTML = ""; return; }
      const done = b.items.filter((i) => ["done", "failed", "skipped"].includes(i.status)).length;
      box.innerHTML = `
        <div style="border:1px solid var(--border);border-radius:8px;padding:10px 12px">
          <div class="row" style="gap:8px;align-items:center;margin-bottom:6px">
            <strong style="font-size:13px">${b.finished_at ? "Last batch" : "Batch running"}</strong>
            <span class="dim" style="font-size:12px">${done} of ${b.items.length} finished</span>
            ${b.finished_at ? "" : `<span class="spinner"></span>`}
          </div>
          <table class="table"><tbody>
            ${b.items.map((i) => {
              const [label, cls] = STATUS[i.status] || [i.status, ""];
              const missing = (i.missing || []).length;
              return `<tr>
                <td><strong>${esc(i.name)}</strong></td>
                <td><span class="chip ${cls}">${esc(label)}</span></td>
                <td class="dim" style="font-size:12px">${esc(i.message || "")}
                  ${i.status === "done" ? `${i.open_items} open item${i.open_items === 1 ? "" : "s"}${missing ? ` · ${missing} thing${missing === 1 ? "" : "s"} not found online` : " · everything found"}` : ""}</td>
                <td class="dim" style="font-size:12px">${i.seconds != null ? `${i.seconds}s` : ""}</td>
                <td>${i.slug ? `<button class="btn btn--ghost btn--sm" data-open="${esc(i.slug)}">Preview</button>` : ""}</td>
              </tr>`;
            }).join("")}
          </tbody></table>
        </div>`;
      box.querySelectorAll("[data-open]").forEach((btn) => btn.addEventListener("click", () => select(btn.dataset.open, FINAL)));
      // Refresh the list as one-pagers land, and once more when the batch ends.
      // The first look only notes where the batch stands: the list was loaded
      // a moment ago on open, and reloading it here fetched it twice.
      if (done && (state.lastDone !== done || (wasRunning && b.finished_at))) {
        state.lastDone = done;
        if (!firstLook) loadList();
      }
      if (firstLook) state.lastDone = done;
    }

    async function pollBatch() {
      try { showBatch(await api.onePagerBatch()); } catch { /* transient */ }
    }

    /* ── Upload form ──────────────────────────────────────────────────── */
    function buildForm() {
      formCard.innerHTML = `
        <div class="card__head">
          <span class="card__title">Create a new one-pager</span>
          <span class="card__hint" style="margin-left:auto">pitch deck (.pdf / .pptx) — or just the website</span>
        </div>
        <div class="stack" style="gap:10px">
          <div class="row wrap" style="gap:10px">
            <input class="input" type="file" id="op-file" accept=".pdf,.pptx" style="max-width:280px">
            <input class="input" id="op-name" placeholder="Startup name *" style="max-width:220px">
            <input class="input" id="op-url" placeholder="Company website" title="Shown on the page as a link, read alongside the deck, and used to find the startup's logo" style="max-width:240px">
          </div>
          <div id="op-sens-wrap" style="display:none">${sensitiveHTML("op")}</div>
          <div class="stack" style="gap:6px">
            <div style="font-size:12px;font-weight:600">Your input <span class="dim" style="font-weight:400">— optional; beats every other source and is kept when the draft is regenerated</span></div>
            ${inputFieldsHTML("op")}
          </div>
          <div class="row wrap" style="gap:14px;align-items:center">
            <label class="row" style="gap:6px;font-size:12px">
              Draft from the deck in
              <select class="input" id="op-draftlang" style="width:auto;padding:2px 6px">
                <option value="de" selected>Deutsch (final version)</option>
                <option value="en">English</option>
              </select>
            </label>
            <label class="row" style="gap:6px;font-size:12px"
                   title="Looks up the company on the web to fill gaps the deck leaves (city, founding year, customers, press)">
              <input type="checkbox" id="op-web" checked> Search the web
            </label>
            <label class="row" style="gap:6px;font-size:12px"
                   title="Free sources and cached results are always tried first; Tavily is only used when they find nothing">
              <input type="checkbox" id="op-paid" checked> allow paid searches (Tavily)
            </label>
            <label class="row" style="gap:6px;font-size:12px">
              <input type="checkbox" id="op-nollm"> without AI draft (deck + images only)
            </label>
            <label class="row" style="gap:6px;font-size:12px">
              <input type="checkbox" id="op-force"> overwrite existing draft
            </label>
            <span class="grow"></span>
            <button class="btn btn--primary" id="op-go">Create draft</button>
          </div>
          <div class="dim" style="font-size:12px" id="op-budget"></div>
          <div class="dim" style="font-size:12px">
            Every one-pager is created in <strong>both Deutsch and English</strong>. The language
            chosen above is drafted from the deck; the other one is translated from it, so both
            state the same facts. Deutsch is the version that gets exported.
            <strong>No deck?</strong> Leave the file empty and enter the website: the one-pager is then built
            from the company's own site (including its Impressum) and web research, like one from the database.
            The whole deck and the website (if given) are read. Location, founding year and team
            size are taken from the deck, the website or the web search unless you enter them.
            The startup's logo is taken from its website unless you upload one. The text is drafted and the
            two pictures are picked by the company GPT (well under a minute) — for a deck, only after you say
            what in it is sensitive, which is removed first. Without the company GPT it is drafted on this Mac
            (Gemma&nbsp;4, about 2–3&nbsp;minutes).
            Save a <code>.ppt</code> as <code>.pptx</code> first.
          </div>
        </div>`;

      const web = formCard.querySelector("#op-web");
      const paid = formCard.querySelector("#op-paid");
      web.addEventListener("change", () => { paid.disabled = !web.checked; });
      loadBudget();

      // The sensitive-data question appears once a deck is chosen.
      const fileIn = formCard.querySelector("#op-file");
      const sensWrap = formCard.querySelector("#op-sens-wrap");
      fileIn.addEventListener("change", () => { sensWrap.style.display = fileIn.files.length ? "" : "none"; });
      wireSensitive(formCard, "op");

      formCard.querySelector("#op-go").addEventListener("click", generate);
      formCard.querySelector("#op-name").addEventListener("keydown", (e) => {
        if (e.key === "Enter") generate();
      });
    }

    /* Web-search credits: shown before anyone spends them. */
    async function loadBudget() {
      const el = formCard.querySelector("#op-budget");
      if (!el) return;
      let b;
      try { b = await api.onePagerSearchBudget(); } catch { b = null; }
      if (!b || b.paid_searches_available == null) {
        el.innerHTML = `Web search: paid balances unavailable — paid searches will be skipped, free and cached ones still run.`;
        return;
      }
      const t = b.tavily, e = b.exa || {}, s = b.serper || {};
      const avail = b.paid_searches_available ?? 0;
      const parts = [];
      if (e.configured) parts.push(`Exa $${(e.monthly_usd - e.used_usd).toFixed(2)} of $${e.monthly_usd} left this month`);
      if (t) parts.push(`Tavily ${t.left} of ${t.limit} credits (last ${b.reserve} kept for scouting)`);
      if (s.configured) parts.push(s.balance == null ? `Serper balance unknown`
        : `Serper ${s.balance} one-time credits (last ${s.reserve} kept for scouting)`);
      el.innerHTML = `
        Web search: up to ${b.per_draft} paid searches per one-pager, free sources and cache first.
        ${parts.join(" · ")} ·
        ${avail > 0 ? `${avail} paid searches available` : `<strong>no paid searches available</strong> — free and cached only`}
        ${b.searxng_ok ? "" : " · free search engine is down"}`;
    }

    function setBusy(on, label) {
      state.busy = on;
      const btn = formCard.querySelector("#op-go");
      if (btn) {
        btn.disabled = on;
        btn.textContent = on ? (label || "Creating…") : "Create draft";
      }
    }

    async function generate() {
      if (state.busy) return;
      const file = formCard.querySelector("#op-file").files[0];
      const name = formCard.querySelector("#op-name").value.trim();
      const url = formCard.querySelector("#op-url").value.trim();
      const draftLang = formCard.querySelector("#op-draftlang").value;
      const noLlm = formCard.querySelector("#op-nollm").checked;
      const webSearch = formCard.querySelector("#op-web").checked;
      const paidSearch = formCard.querySelector("#op-paid").checked;
      const force = formCard.querySelector("#op-force").checked;
      const input = readInputFields(formCard, "op");

      if (!file && !url) { toast("Choose a pitch deck, or enter the company website", "error"); return; }
      if (!name) { toast("Enter the startup name", "error"); return; }
      let sensitive = null;
      if (file && !noLlm) {
        const s = readSensitive(formCard, "op");
        if (s.error) { toast(s.error, "error"); return; }
        sensitive = s.value;
      }

      setBusy(true);
      logCard.style.display = "";
      logCard.innerHTML = `<div class="row" style="gap:10px;padding:4px 0">
          <span class="spinner"></span>
          <span class="dim">Reading the deck, extracting images${noLlm ? "" :
            `, drafting in ${LANG_NAME[draftLang]} and translating`}…</span>
        </div>`;

      try {
        const res = await api.generateOnePager({ file, name, url, noLlm, force, draftLang, webSearch, paidSearch, sensitive, ...input });
        await loadList();
        renderLog(res.draft);
        toast(`Draft for "${res.draft.name}" created in Deutsch and English`);
        select(res.draft.slug, FINAL);
      } catch (err) {
        logCard.innerHTML = `<div class="empty" style="padding:16px">
            <div class="empty__title">Creation failed</div>
            <div>${esc(err.message)}</div>
          </div>`;
      } finally {
        setBusy(false);
        loadBudget();
      }
    }

    function renderLog(draft) {
      const blocks = LANGS.filter((l) => draft.versions[l]).map((l) => {
        const q = draft.versions[l].open_questions || [];
        return `
          <div style="margin-top:8px">
            <div class="dim" style="font-size:12px;margin-bottom:4px">
              <strong>${LANG_NAME[l]}</strong>${l === FINAL ? " (final)" : ""} —
              ${q.length} item${q.length === 1 ? "" : "s"} a person needs to check:
            </div>
            <ul style="margin:0;padding-left:18px;font-size:12.5px;line-height:1.55">
              ${q.map((x) => `<li>${esc(x)}</li>`).join("") || `<li class="dim">none</li>`}
            </ul>
          </div>`;
      }).join("");
      logCard.innerHTML = `
        <div class="card__head">
          <span class="card__title">${esc(draft.name)}</span>
          <span class="chip">Draft</span>
          <span class="grow"></span>
          <button class="btn btn--ghost btn--sm" id="op-log-close">Close</button>
        </div>
        ${draft.claim ? `<div style="font-size:15px;margin-bottom:4px">${esc(draft.claim)}</div>` : ""}
        ${blocks}`;
      logCard.querySelector("#op-log-close").addEventListener("click", () => {
        logCard.style.display = "none";
      });
    }

    /* ── Existing drafts ──────────────────────────────────────────────── */
    async function loadList() {
      try {
        const res = await api.listOnePagers();
        state.drafts = res.one_pagers || [];
      } catch (err) {
        listCard.innerHTML = `<div class="empty"><div class="empty__title">Couldn't load drafts</div>
                               <div>${esc(err.message)}</div></div>`;
        return;
      }
      renderList();
    }

    function versionChip(d, lang) {
      const v = d.versions[lang];
      if (!v) return `<span class="chip" style="opacity:.55" title="No ${LANG_NAME[lang]} version yet">${LANG_SHORT[lang]} missing</span>`;
      const n = v.open_questions.length;
      const cls = v.status === "approved" ? "chip--brand" : n ? "chip--warning" : "";
      const title = `${LANG_NAME[lang]}: ${v.status}, ${n} open item${n === 1 ? "" : "s"}`;
      return `<span class="chip ${cls}" title="${esc(title)}">${LANG_SHORT[lang]} · ${esc(v.status)}${n ? ` · ${n}` : ""}</span>`;
    }

    function renderList() {
      if (!state.drafts.length) {
        listCard.innerHTML = `<div class="card__head"><span class="card__title">One-pagers</span></div>
          <div class="empty" style="padding:20px"><div>No drafts yet. Upload a pitch deck above.</div></div>`;
        return;
      }
      const q = (state.listFilter || "").toLowerCase();
      const shown = q ? state.drafts.filter((d) => `${d.name} ${d.claim || ""}`.toLowerCase().includes(q)) : state.drafts;
      listCard.innerHTML = `
        <div class="card__head">
          <span class="card__title">One-pagers</span>
          <span class="chip">${q ? `${shown.length} of ` : ""}${state.drafts.length}</span>
          <input class="input" id="op-list-filter" placeholder="Filter by startup or claim…" style="max-width:240px;margin-left:8px" value="${esc(state.listFilter || "")}">
          <span class="grow"></span>
          <span id="op-bulk" style="display:flex;gap:8px;align-items:center"></span>
        </div>
        <div class="table-wrap">
          <table class="table">
            <thead><tr><th style="width:28px"><input type="checkbox" class="select-all" title="Select all shown · Shift+click selects a range · Esc clears"></th><th>Startup</th><th>Claim (Deutsch)</th><th>Versions</th><th>Updated</th><th class="col-actions"></th></tr></thead>
            <tbody>
              ${shown.map((d) => `
                <tr data-slug="${esc(d.slug)}" style="cursor:pointer">
                  <td><input type="checkbox" class="row-select" data-id="${esc(d.slug)}"></td>
                  <td><strong>${esc(d.name)}</strong></td>
                  <td class="truncate dim" style="max-width:280px">${esc(d.claim, "—")}</td>
                  <td style="white-space:nowrap">${LANGS.map((l) => versionChip(d, l)).join(" ")}</td>
                  <td class="dim">${fmt.dateTime(new Date(d.updated_at * 1000).toISOString())}</td>
                  <td class="col-actions" style="white-space:nowrap">
                    <button class="btn btn--ghost btn--sm" data-act="preview" data-slug="${esc(d.slug)}">Preview</button>
                    <button class="btn btn--ghost btn--sm" data-act="delete" data-slug="${esc(d.slug)}" data-name="${esc(d.name)}"
                            title="Delete this one-pager and free its disk space">🗑</button>
                    ${d.versions[FINAL]
                      ? `<button class="btn btn--ghost btn--sm" data-act="pptx" data-slug="${esc(d.slug)}" data-lang="${FINAL}"
                            title="Editable PowerPoint, Deutsch (final version)">PPTX (DE)</button>`
                      : ""}
                  </td>
                </tr>`).join("")}
            </tbody>
          </table>
        </div>`;

      const filterEl = listCard.querySelector("#op-list-filter");
      filterEl.addEventListener("input", () => {
        state.listFilter = filterEl.value;
        const pos = filterEl.selectionStart;
        renderList();
        const again = listCard.querySelector("#op-list-filter");
        again.focus();
        again.setSelectionRange(pos, pos);
      });
      state.ticked.forEach((slug) => { if (!state.drafts.some((d) => d.slug === slug)) state.ticked.delete(slug); });
      wireSelection(listCard, { ids: shown.map((d) => d.slug), selected: state.ticked, onChange: renderList });
      const bulk = listCard.querySelector("#op-bulk");
      const n = state.ticked.size;
      bulk.innerHTML = n ? `<strong style="font-size:12px">${n} selected</strong>
        <button class="btn btn--sm" id="op-delete-sel" title="Delete the selected one-pagers and free their disk space">🗑 Delete selected</button>
        <button class="btn btn--ghost btn--sm" id="op-clear-sel">Clear (Esc)</button>` : "";
      bulk.querySelector("#op-delete-sel")?.addEventListener("click", deleteSelectedOnePagers);
      bulk.querySelector("#op-clear-sel")?.addEventListener("click", () => { state.ticked.clear(); renderList(); });

      listCard.querySelectorAll('[data-act="delete"]').forEach((b) =>
        b.addEventListener("click", (e) => { e.stopPropagation(); deleteOnePager(b.dataset.slug, b.dataset.name); }));
      listCard.querySelectorAll('[data-act="pptx"]').forEach((b) =>
        b.addEventListener("click", (e) => { e.stopPropagation(); downloadPptx(b.dataset.slug, b.dataset.lang, b); }));
      listCard.querySelectorAll('[data-act="preview"]').forEach((b) =>
        b.addEventListener("click", (e) => { e.stopPropagation(); select(b.dataset.slug); }));
      listCard.querySelectorAll("tr[data-slug]").forEach((tr) =>
        tr.addEventListener("click", () => select(tr.dataset.slug)));
    }

    /* ── Preview ──────────────────────────────────────────────────────── */
    function select(slug, lang) {
      state.selected = slug;
      const d = state.drafts.find((x) => x.slug === slug);
      const has = (l) => !!(d && d.versions[l]);
      // Keep the language the person last looked at, unless this startup lacks it.
      let cur = lang || state.lang;
      if (!has(cur)) cur = LANGS.find(has) || FINAL;
      state.lang = cur;
      const other = cur === "de" ? "en" : "de";

      const toggle = LANGS.map((l) => `
        <button class="btn btn--sm ${l === cur ? "btn--primary" : "btn--ghost"}" data-lang="${l}"
                ${has(l) ? "" : "disabled"} title="${has(l) ? "" : `No ${LANG_NAME[l]} version yet`}">
          ${LANG_NAME[l]}${l === FINAL ? " (final)" : ""}
        </button>`).join("");

      const translateBtn = has(cur)
        ? `<button class="btn btn--ghost btn--sm" id="op-translate"
                   title="Translate the ${LANG_NAME[cur]} version into ${LANG_NAME[other]}">
             ${has(other) ? `Update ${LANG_NAME[other]} from ${LANG_NAME[cur]}` : `Create ${LANG_NAME[other]} version`}
           </button>`
        : "";

      previewEl.innerHTML = `
        <div class="card" style="margin-top:var(--gap)">
          <div class="card__head" style="flex-wrap:wrap;gap:8px">
            <span class="card__title">Preview — ${esc(d ? d.name : slug)}</span>
            <span class="row" style="gap:4px">${toggle}</span>
            <span class="grow"></span>
            ${translateBtn}
            <button class="btn btn--ghost btn--sm" id="op-delete" title="Delete this one-pager and free its disk space">🗑 Delete</button>
            ${has(cur) ? `
              <a class="btn btn--ghost btn--sm" href="${api.onePagerPreviewUrl(slug, cur)}" target="_blank" rel="noopener">Open in new tab</a>
              <button class="btn btn--ghost btn--sm" data-act="pptx" data-slug="${esc(slug)}" data-lang="${cur}">Download PowerPoint (${LANG_SHORT[cur]})</button>` : ""}
          </div>
          <div class="dim" style="font-size:12px;margin-bottom:8px">
            Edit the YAML file <code>templates/one_pager/data/${esc(slug)}.${cur}.yaml</code> —
            enter the two images there too, in both language files.
            ${cur === FINAL ? "" : "This is the English version, for reading and sharing; the Deutsch version is the one that gets exported."}
          </div>
          ${d ? factsPanelHTML(d) : ""}
          ${d ? inputPanelHTML(d) : ""}
          ${has(cur)
            ? `<div class="op-frame" style="width:100%;overflow:hidden;border:1px solid var(--border);border-radius:8px;background:#E6E6E6">
                 <iframe src="${api.onePagerPreviewUrl(slug, cur)}" scrolling="no"
                   style="width:${FRAME_W}px;height:${FRAME_H}px;border:0;display:block;transform-origin:0 0"
                   title="One-pager preview (${LANG_NAME[cur]})"></iframe>
               </div>`
            : `<div class="empty" style="padding:20px"><div>No version to preview yet.</div></div>`}
        </div>`;

      fitFrame();
      previewEl.querySelectorAll("[data-lang]").forEach((b) =>
        b.addEventListener("click", () => select(slug, b.dataset.lang)));
      const tb = previewEl.querySelector("#op-translate");
      if (tb) tb.addEventListener("click", () => translate(slug, cur, other, has(other), tb));
      previewEl.querySelectorAll("[data-usefact]").forEach((b) =>
        b.addEventListener("click", () => useFact(slug, b.dataset.usefact, b.dataset.value, b)));
      const fo = previewEl.querySelector("#facts-ok");
      if (fo) fo.addEventListener("click", () => confirmFacts(slug, fo));
      previewEl.querySelectorAll('[data-act="pptx"]').forEach((b) =>
        b.addEventListener("click", () => downloadPptx(b.dataset.slug, b.dataset.lang, b)));
      previewEl.querySelector("#op-delete")?.addEventListener("click", () => deleteOnePager(slug, d ? d.name : slug));
      const rb = previewEl.querySelector("#rg-go");
      if (rb) rb.addEventListener("click", () => regenerate(slug, rb));
      wireSensitive(previewEl, "rg");
      previewEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }

    /* The rendered page is a fixed 1280x720 slide (+ its 24px margin); scale
       the whole iframe to the card's width so the page is seen entire. */
    function fitFrame() {
      const box = previewEl.querySelector(".op-frame");
      const frame = box && box.querySelector("iframe");
      if (!frame) return;
      const k = Math.min(1, box.clientWidth / FRAME_W);
      frame.style.transform = `scale(${k})`;
      box.style.height = `${Math.ceil(FRAME_H * k)}px`;
    }
    window.addEventListener("resize", fitFrame);

    /* ── Facts (F6): what the page prints, where it came from, what else the
       sources said. A conflict blocks export until a person settles it or
       presses "Facts checked". ─────────────────────────────────────────── */
    const FACT_LABEL = { team_size: "Team size", founded: "Founded", location: "Location" };
    const KIND_LABEL = {
      manual: "your input", deck: "pitch deck", own_site: "company website", own_imprint: "Impressum",
      linkedin: "LinkedIn", registry: "company register", news: "third-party page", news_fresh: "recent article",
      aggregator: "investor database (often outdated)", database: "HubDrive record", jobboard: "job board", model: "model",
    };
    function srcLink(src) {
      if (!src) return "—";
      const label = KIND_LABEL[src.kind] || src.kind;
      return /^https?:/.test(src.url || "")
        ? `<a href="${esc(src.url)}" target="_blank" rel="noopener">${esc(label)}</a>` : esc(label);
    }
    function factsPanelHTML(d) {
      const v = d.versions[FINAL] || d.versions[LANGS.find((l) => d.versions[l])] || {};
      const f = v.facts;
      if (!f) return "";
      const conflicts = Object.values(f).filter((x) => x && x.conflict).length;
      const rows = Object.keys(FACT_LABEL).filter((k) => f[k]).map((k) => {
        const x = f[k];
        // One row per distinct value, with every source that gives it.
        const byValue = new Map();
        for (const a of x.alternatives || []) {
          if (!byValue.has(a.value)) byValue.set(a.value, []);
          byValue.get(a.value).push(a);
        }
        const alts = [...byValue].map(([val, srcs]) => `
          <div>${esc(val)} <span class="dim">(${srcs.map(srcLink).join(", ")})</span>
            <button class="btn btn--ghost btn--sm" data-usefact="${k}" data-value="${esc(val)}"
                    title="Print this value instead (kept as your input)">Use this</button></div>`).join("");
        return `<tr>
          <td><strong>${FACT_LABEL[k]}</strong></td>
          <td>${x.value ? esc(x.value) : `<span class="dim">not printed</span>`}
            ${x.conflict ? `<span class="chip chip--warning" title="Sources disagree">sources disagree</span>` : ""}
            ${x.reason === "manual" ? `<span class="chip chip--brand">your input</span>` : ""}</td>
          <td>${srcLink(x.source)}</td>
          <td style="font-size:12px">${alts || `<span class="dim">—</span>`}</td>
        </tr>`;
      }).join("");
      const rejected = v.sources_rejected || [];
      return `
        <div style="margin-bottom:10px;border:1px solid var(--border);border-radius:8px;padding:8px 12px">
          <div class="row" style="gap:8px;align-items:center;margin-bottom:6px">
            <strong style="font-size:13px">Facts</strong>
            <span class="dim" style="font-size:12px">decided by source rank — the model never sets these</span>
            <span class="grow"></span>
            ${conflicts && !v.facts_confirmed
              ? `<span class="chip chip--warning">${conflicts} conflict${conflicts === 1 ? "" : "s"} — export blocked</span>
                 <button class="btn btn--primary btn--sm" id="facts-ok" title="You checked the values above">Facts checked</button>`
              : v.facts_confirmed ? `<span class="chip chip--brand">facts checked</span>` : ""}
          </div>
          <table class="table"><thead><tr><th>Fact</th><th>On the page</th><th>Source</th><th>Other sources say</th></tr></thead>
            <tbody>${rows}</tbody></table>
          ${rejected.length ? `<details style="margin-top:6px;font-size:12px"><summary class="dim">
              ${rejected.length} page${rejected.length === 1 ? "" : "s"} rejected as not about this company</summary>
              <ul style="margin:4px 0 0;padding-left:18px">${rejected.map((r) =>
                `<li><a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.url)}</a> — <span class="dim">${esc(r.reason)}</span></li>`).join("")}</ul>
            </details>` : ""}
        </div>`;
    }

    async function useFact(slug, field, value, btn) {
      btn.disabled = true;
      try {
        await api.editOnePagerFacts(slug, { field, value });
        toast(`${FACT_LABEL[field]} set to “${value}” (kept as your input)`);
        await loadList();
        select(slug, state.lang);
      } catch (err) { toast(err.message, "error"); btn.disabled = false; }
    }

    async function confirmFacts(slug, btn) {
      btn.disabled = true;
      try {
        await api.editOnePagerFacts(slug, { confirm: true });
        toast("Facts checked — export unblocked");
        await loadList();
        select(slug, state.lang);
      } catch (err) { toast(err.message, "error"); btn.disabled = false; }
    }

    /* The panel is prefilled with the input given last time, so what's shown is
       exactly what will be used: clearing a field clears that input. */
    function inputPanelHTML(d) {
      const v = d.versions[FINAL] || d.versions[LANGS.find((l) => d.versions[l])] || {};
      const m = v.manual || {};
      const given = ["location", "founded", "team_size", "notes", "logo"].filter((k) => m[k]);
      return `
        <details class="op-input" style="margin-bottom:10px;border:1px solid var(--border);border-radius:8px;padding:8px 12px">
          <summary style="cursor:pointer;font-size:13px;font-weight:600">
            Your input${given.length ? ` <span class="chip">${given.length} given</span>` : ""}
            <span class="dim" style="font-weight:400"> — change it and regenerate (both languages)</span>
          </summary>
          <div class="stack" style="gap:8px;margin-top:10px">
            <input class="input" id="rg-url" placeholder="Company website" value="${esc(v.website || "")}" style="max-width:320px">
            ${inputFieldsHTML("rg", m)}
            ${m.logo ? `<div class="dim" style="font-size:12px">Your uploaded logo is kept unless you choose a new one.</div>` : ""}
            ${d.has_deck ? sensitiveHTML("rg") : ""}
            <div class="row" style="gap:10px;align-items:center">
              <button class="btn btn--primary btn--sm" id="rg-go" ${d.has_deck ? "" : "disabled"}>Regenerate with this input</button>
              <span class="dim" style="font-size:12px">${d.has_deck
                ? "Redrafts from the kept deck — about 2–3 minutes. Searches are usually cached (free). Edits made directly in the YAML are replaced."
                : "This draft's deck wasn't kept (it predates regeneration). Upload the deck again above with “overwrite existing draft” — your input there is used."}</span>
            </div>
          </div>
        </details>`;
    }

    async function regenerate(slug, btn) {
      const panel = previewEl.querySelector(".op-input");
      const input = readInputFields(panel, "rg");
      const url = (panel.querySelector("#rg-url")?.value || "").trim();
      // asked only when the one-pager is redrafted from a kept deck
      const s = panel.querySelector("#rg-sens") ? readSensitive(panel, "rg") : { value: null };
      if (s.error) { toast(s.error, "error"); return; }
      if (!confirmAction("Redraft this one-pager in both languages with this input? " +
                         "Edits made directly in its YAML files will be replaced.")) return;
      btn.disabled = true;
      btn.textContent = "Regenerating…";
      try {
        const res = await api.regenerateOnePager(slug, { url, sensitive: s.value, ...input });
        await loadList();
        renderLog(res.draft);
        logCard.style.display = "";
        toast(`"${res.draft.name}" regenerated`);
        select(slug, state.lang);
      } catch (err) {
        toast(err.message, "error");
        btn.disabled = false;
        btn.textContent = "Regenerate with this input";
      } finally {
        loadBudget();
      }
    }

    function megabytes(n) { return n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`; }

    /* Permanently removes both language files, the extracted images and the
       kept deck. The source (a database record, a website, your own deck) is
       untouched, so the one-pager can be created again. */
    /* A plain download link showed nothing when the export was refused (open
       problems on the page, e.g. unconfirmed facts) — the 422 was swallowed.
       Fetch it instead, say why, and offer to export it as a marked draft. */
    async function downloadPptx(slug, lang, btn, draft = false) {
      const label = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Exporting…";
      try {
        const res = await fetch(api.onePagerPptxUrl(slug, lang, draft));
        if (!res.ok) {
          let detail = `HTTP ${res.status}`;
          try { detail = (await res.json()).detail || detail; } catch { /* keep the status */ }
          const problems = String(detail).split("\n").map((l) => l.trim()).filter((l) => l.startsWith("-")).map((l) => l.replace(/^-\s*/, ""));
          if (res.status === 422 && problems.length && !draft) {
            if (confirmAction(`This one-pager can't be exported as final yet:\n\n• ${problems.join("\n• ")}\n\n` +
                              `Download it as a DRAFT anyway? The slide gets an "ENTWURF" tab you can delete once it is fixed.`)) {
              btn.disabled = false; btn.textContent = label;
              return downloadPptx(slug, lang, btn, true);
            }
            return;
          }
          toast(String(detail).slice(0, 300), "error");
          return;
        }
        const blob = await res.blob();
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = `${slug}_onepager_${lang}${draft ? "_draft" : ""}.pptx`;
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(a.href), 10000);
        toast(draft ? "Downloaded as draft" : "Downloaded");
      } catch (err) {
        toast(`Download failed: ${err.message}`, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = label;
      }
    }

    /* Several at once: the same delete as the single button, one after the
       other, then ONE refresh. A failure on one doesn't stop the rest. */
    const ONEPAGER_REASONS = ["Not needed any more", "Duplicate", "Will be made again", "Wrong startup"];

    async function deleteSelectedOnePagers() {
      const picked = state.drafts.filter((d) => state.ticked.has(d.slug));
      if (!picked.length) return;
      const names = picked.slice(0, 8).map((d) => d.name).join(", ") + (picked.length > 8 ? ` … and ${picked.length - 8} more` : "");
      const reason = await askReason(`Delete ${picked.length} one-pager${picked.length === 1 ? "" : "s"}?\n\n${names}\n\n` +
          `Both language versions, the extracted images and any saved deck of each go to the Trash.`,
          { suggestions: ONEPAGER_REASONS });
      if (!reason) return;
      let ok = 0;
      const failed = [];
      for (const d of picked) {
        try { await api.deleteOnePager(d.slug, reason); ok++; state.ticked.delete(d.slug); }
        catch (err) { failed.push(`${d.name}: ${err.message}`); }
      }
      const gone = picked.filter((d) => !state.ticked.has(d.slug)).map((d) => d.slug);
      if (gone.includes(state.selected)) { state.selected = null; previewEl.innerHTML = ""; }
      toast(`Moved ${ok} one-pager${ok === 1 ? "" : "s"} to the Trash${failed.length ? `; ${failed.length} failed: ${failed[0]}` : ""}`,
            failed.length ? "error" : undefined);
      await loadList();
    }

    async function deleteOnePager(slug, name) {
      let disk = null;
      try { disk = await api.onePagerDisk(slug); } catch { /* still allow the delete */ }
      const what = disk
        ? `Frees ${megabytes(disk.bytes)}: both language versions${disk.has_images ? ", the extracted images" : ""}${disk.has_deck ? " and the saved copy of the pitch deck" : ""}.`
        : "Removes both language versions, the extracted images and the saved deck.";
      const reason = await askReason(`Delete the one-pager for "${name}"?\n\n${what} It goes to the Trash; the space is freed when the Trash is emptied.`,
        { suggestions: ONEPAGER_REASONS });
      if (!reason) return;
      try {
        await api.deleteOnePager(slug, reason);
        toast(`"${name}" moved to the Trash`);
        if (state.selected === slug) { state.selected = null; previewEl.innerHTML = ""; }
        await loadList();
      } catch (err) { toast(err.message, "error"); }
    }

    async function translate(slug, from, to, exists, btn) {
      if (exists && !confirmAction(
        `Replace the ${LANG_NAME[to]} version with a fresh translation of the ${LANG_NAME[from]} one? ` +
        `Any edits made directly in the ${LANG_NAME[to]} file will be lost.`)) return;
      btn.disabled = true;
      btn.textContent = "Translating…";
      try {
        await api.translateOnePager(slug, from, exists);
        toast(`${LANG_NAME[to]} version ${exists ? "updated" : "created"}`);
        await loadList();
        select(slug, to);
      } catch (err) {
        toast(err.message, "error");
        btn.disabled = false;
        btn.textContent = exists ? `Update ${LANG_NAME[to]} from ${LANG_NAME[from]}` : `Create ${LANG_NAME[to]} version`;
      }
    }

    buildDbCard();
    buildForm();
    await loadList();
    const stopBatchPoll = poll(pollBatch, () => (state.batchRunning ? 4000 : 30000));
    const stopEsc = clearOnEscape(state.ticked, () => renderList());
    return () => { stopBatchPoll(); stopEsc(); window.removeEventListener("resize", fitFrame); };
  },
};
