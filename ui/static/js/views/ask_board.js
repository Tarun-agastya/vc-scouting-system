/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Ask HubDrive: the board (U3), contacts and email drafts (U4)
   One use case worked like a CRM: a column per stage, Top 3 pins, a next
   step with its date, notes, the contact email the startup publishes, and a
   draft first email. HubDrive only writes the draft; the person sends it.
   Used by views/ask.js (#/ask?id=…&tab=board).
   ══════════════════════════════════════════════════════════════════════════ */

import { api, esc } from "../api.js";
import { toast, askReason } from "../router.js";
import { t, locale } from "../i18n.js";

const FIT_LABEL = { strong: "Strong fit", partial: "Partial fit", weak: "Weak fit", no: "No fit", unjudged: "Not judged" };
const FIT_CLS = { strong: "fit--strong", partial: "fit--partial" };
const NEWS = { funding: "Funding", insolvency: "Insolvency", news: "News" };

const today = () => new Date().toISOString().slice(0, 10);
const short = (iso) => (iso ? new Date(iso + (iso.length === 10 ? "T00:00:00" : "")).toLocaleDateString(locale, { day: "numeric", month: "short" }) : "");

/** Every candidate that belongs on the board, with its need. */
export function boardItems(d) {
  const out = [];
  d.results.forEach((a, n) => a.candidates.forEach((c) => {
    const worked = c.stage !== "found" || c.pinned || c.is_new;
    if (worked || c.fit === "strong" || c.fit === "partial") out.push({ ...c, need: a.title, needIndex: n });
  }));
  return out;
}

function contactLine(c) {
  if (!c.startup_id) return `<span class="dim">Add to HubDrive to find a contact</span>`;
  if (c.contact_email) return `<span class="board__mail">${esc(c.contact_email)}</span>`;
  if (c.contact_status === "none") return `<span class="dim">None published</span>`;
  if (c.contact_status === "removed") return `<span class="dim">Removed</span>`;
  return `<span class="dim">No contact yet</span>`;
}

function card(c, selected) {
  const overdue = c.next_step_at && c.next_step_at <= today();
  return `
    <article class="board__card ${selected ? "is-selected" : ""}" draggable="true" data-card="${c.id}" tabindex="0"
      aria-label="${esc(c.name)} — ${esc(c.need)}">
      <div class="row" style="gap:6px;align-items:flex-start">
        <strong class="board__name">${c.pinned ? `<span class="board__pin" title="Top 3">★</span> ` : ""}${esc(c.name)}</strong>
        ${c.is_new ? `<span class="chip chip--brand chip--xs">New</span>` : ""}
      </div>
      <div class="board__need">${esc(c.need)}</div>
      <div class="row wrap" style="gap:4px">
        <span class="fit ${FIT_CLS[c.fit] || "fit--weak"}">${FIT_LABEL[c.fit] || c.fit}</span>
        ${c.origin === "web" ? `<span class="chip chip--xs">Web</span>` : ""}
        ${c.website_status === "dead" ? `<span class="chip chip--danger chip--xs">Website gone</span>` : ""}
        ${(c.news || []).slice(0, 2).map((x) => `<span class="chip chip--xs ${x.kind === "insolvency" ? "chip--danger" : x.kind === "funding" ? "chip--brand" : ""}">${NEWS[x.kind] || "News"}</span>`).join("")}
      </div>
      ${c.next_step || c.next_step_at ? `
        <div class="board__next ${overdue ? "is-due" : ""}">${c.next_step_at ? `${short(c.next_step_at)} · ` : ""}${esc(c.next_step || "Next step")}</div>` : ""}
      <div class="board__contact">${contactLine(c)}</div>
    </article>`;
}

function editor(d, c) {
  const stages = d.stage_list.map((s) => `<option value="${s.key}" ${c.stage === s.key ? "selected" : ""}>${esc(s.label)}</option>`).join("");
  const contact = !c.startup_id
    ? `<div class="dim">This one was found on the web and isn't in HubDrive yet.
         <button class="btn btn--sm" data-add="${c.id}" style="margin-left:6px">Add to HubDrive</button></div>`
    : c.contact_email
      ? `<div><span class="board__mail">${esc(c.contact_email)}</span>
           ${c.contact_source_url ? ` <a class="dim" href="${esc(c.contact_source_url)}" target="_blank" rel="noopener">source page ↗</a>` : c.contact_status === "manual" ? ` <span class="dim">typed in by hand</span>` : ""}
           <button class="btn btn--ghost btn--sm" data-remove-contact="${c.startup_id}" style="margin-left:6px">Remove</button></div>`
      : c.contact_status === "none"
        ? `<div><strong>None published</strong> <span class="dim">— never guessed. Their own pages list no general address.</span></div>`
        : `<div class="dim">Not looked up yet.</div>`;
  return `
    <div class="card board__edit stack" style="gap:12px" data-edit="${c.id}">
      <div class="row wrap" style="gap:8px;align-items:baseline">
        <strong style="font-size:15px">${esc(c.name)}</strong>
        <span class="dim">${esc(c.need)}</span>
        ${c.website ? `<a class="ask__site" href="${esc(c.website)}" target="_blank" rel="noopener">${esc(c.website.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, ""))}</a>` : ""}
        <span style="flex:1"></span>
        <button class="btn btn--ghost btn--sm" data-close aria-label="Close">✕</button>
      </div>
      ${c.usp_line ? `<div class="ask__usp">${esc(c.usp_line)}</div>` : ""}
      <div class="board__grid">
        <label class="stack" style="gap:4px"><span class="field__label">Stage</span>
          <select class="select" data-f="stage">${stages}</select></label>
        <label class="stack" style="gap:4px"><span class="field__label">Next step</span>
          <input class="input" data-f="next_step" maxlength="300" value="${esc(c.next_step || "")}" placeholder="e.g. Follow up if no reply"></label>
        <label class="stack" style="gap:4px"><span class="field__label">Date</span>
          <input class="input" type="date" data-f="next_step_at" value="${esc(c.next_step_at || "")}"></label>
        <label class="row" style="gap:6px;align-self:end;padding-bottom:8px"><input type="checkbox" data-f="pinned" ${c.pinned ? "checked" : ""}> Top 3</label>
      </div>
      <label class="stack" style="gap:4px"><span class="field__label">Note <span class="dim">(colleagues see it)</span></span>
        <textarea class="textarea" data-f="note" maxlength="4000" style="min-height:60px">${esc(c.note || "")}</textarea></label>
      <div class="row wrap" style="gap:8px">
        <button class="btn btn--primary btn--sm" data-save>Save</button>
        ${c.startup_id ? `<button class="btn btn--sm" data-draft>Write first email</button>` : ""}
        ${!c.startup_id ? "" : c.one_pager?.status === "ready"
          ? `<a class="btn btn--sm" href="${esc(api.onePagerPreviewUrl(c.one_pager.slug))}" target="_blank" rel="noopener">One-pager ↗</a>`
          : c.one_pager?.status === "making"
            ? `<span class="chip chip--xs">One-pager being made…</span>`
            : `<button class="btn btn--sm" data-board-onepager title="Researches the startup and drafts a GT Hub one-pager — about 2–3 minutes">Create one-pager</button>`}
      </div>
      ${c.reason ? `<div class="ask__why"><strong>Why ${esc((FIT_LABEL[c.fit] || c.fit || "").toLowerCase())}:</strong> ${esc(c.reason)}</div>` : ""}
      <div class="board__contact-box"><span class="ask__label">Contact</span> ${contact}</div>
      ${(c.news || []).length ? `
        <div class="stack" style="gap:4px"><span class="ask__label">News</span>
          ${c.news.map((x) => `<a class="ask__site" href="${esc(x.url)}" target="_blank" rel="noopener">${NEWS[x.kind] || "News"} · ${esc(x.title)}</a>`).join("")}</div>` : ""}
    </div>`;
}

export function boardHtml(d, st) {
  const items = boardItems(d).filter((c) => st.need === "all" || String(c.needIndex) === st.need);
  const selected = items.find((c) => c.id === st.open);
  const cj = d.contact_job;
  const finding = cj && ["queued", "running"].includes(cj.status);
  return `
    <div class="stack" style="gap:12px">
      <div class="card row wrap board__bar" style="gap:10px;align-items:center">
        <select class="select select--sm" id="board-need" aria-label="Need">
          <option value="all">All needs</option>
          ${d.results.map((a, i) => `<option value="${i}" ${st.need === String(i) ? "selected" : ""}>${esc(a.title)}</option>`).join("")}
        </select>
        <label class="row" style="gap:6px;font-size:12.5px" title="Used in the email when the partner isn't named">
          Partner's sector <input class="input input--sm" id="board-sector" style="width:170px" maxlength="200"
            value="${esc(d.partner_sector || "")}" placeholder="e.g. logistics"></label>
        <span style="flex:1"></span>
        <button class="btn btn--sm" id="board-contacts" ${finding ? "disabled" : ""}
          title="Looks up the email each shortlisted or Top 3 startup publishes on its own site">
          ${finding ? `Finding contacts… ${cj.progress?.done ?? 0}/${cj.progress?.total ?? "?"}` : "Find contact emails"}</button>
        <button class="btn btn--sm" id="board-onepagers" title="One-pagers for the Top 3 (or the first five shortlisted)">One-pagers</button>
        <a class="btn btn--sm" href="${api.useCaseCsvUrl(d.id)}" download>Export CSV</a>
        <button class="btn btn--sm" id="board-close">${d.closed ? "Reopen use case" : "Close use case"}</button>
      </div>
      ${d.closed ? `<div class="card dim" style="font-size:13px">Closed — the nightly search and the website watch leave it alone. Reopen to work on it again.</div>` : ""}
      ${selected ? editor(d, selected) : `<div class="dim" style="font-size:12.5px">Click a startup to change its stage, add a next step or a note, or write the first email. Drag cards between columns on a computer.</div>`}
      <div class="board" role="list">
        ${d.stage_list.map((s) => {
          const col = items.filter((c) => c.stage === s.key)
            .sort((a, b) => (b.pinned - a.pinned) || ((a.next_step_at || "9") < (b.next_step_at || "9") ? -1 : 1));
          return `
            <section class="board__col" data-stage="${s.key}" role="listitem">
              <header class="board__head"><span>${esc(s.label)}</span><span class="dim">${col.length}</span></header>
              ${col.map((c) => card(c, c.id === st.open)).join("") || `<div class="board__empty dim">—</div>`}
            </section>`;
        }).join("")}
      </div>
    </div>`;
}

export function wireBoard(el, d, st, ctx) {
  const items = boardItems(d);
  const byId = Object.fromEntries(items.map((c) => [c.id, c]));
  const save = async (cid, body, msg) => {
    try { ctx.set(await api.editCandidate(d.id, cid, body)); if (msg) toast(msg); }
    catch (err) { toast(err.message, "error"); }
  };

  el.querySelector("#board-need")?.addEventListener("change", (e) => { st.need = e.target.value; ctx.render(); });
  el.querySelector("#board-sector")?.addEventListener("change", async (e) => {
    try { ctx.set(await api.editUseCase(d.id, { partner_sector: e.target.value })); toast("Saved"); }
    catch (err) { toast(err.message, "error"); }
  });
  el.querySelector("#board-contacts")?.addEventListener("click", async () => {
    try { ctx.set(await api.findContacts(d.id)); toast("Looking up contact emails — runs on its own"); }
    catch (err) { toast(err.message, "error"); }
  });
  el.querySelector("#board-onepagers")?.addEventListener("click", async () => {
    const ids = [...new Set([...items.filter((c) => c.pinned), ...items.filter((c) => c.stage === "shortlisted")]
      .filter((c) => c.startup_id).map((c) => c.startup_id))].slice(0, 5);
    if (!ids.length) return toast("Pin a Top 3 or shortlist startups first", "error");
    try { await api.createOnePagersFromDb({ startup_ids: ids, draft_lang: "de" }); toast(`One-pagers started for ${ids.length}`); location.hash = "#/onepager"; }
    catch (err) { toast(err.message, "error"); }
  });
  el.querySelector("#board-close")?.addEventListener("click", async () => {
    try { ctx.set(await api.editUseCase(d.id, { status: d.closed ? "open" : "closed" })); toast(d.closed ? "Reopened" : "Use case closed"); }
    catch (err) { toast(err.message, "error"); }
  });

  el.querySelectorAll("[data-card]").forEach((node) => {
    const open = () => { st.open = st.open === node.dataset.card ? null : node.dataset.card; ctx.render(); };
    node.addEventListener("click", open);
    node.addEventListener("keydown", (e) => { if (e.key === "Enter") open(); });
    node.addEventListener("dragstart", (e) => { e.dataTransfer.setData("text/plain", node.dataset.card); node.classList.add("is-dragging"); });
    node.addEventListener("dragend", () => node.classList.remove("is-dragging"));
  });
  el.querySelectorAll("[data-stage]").forEach((col) => {
    col.addEventListener("dragover", (e) => { e.preventDefault(); col.classList.add("is-over"); });
    col.addEventListener("dragleave", () => col.classList.remove("is-over"));
    col.addEventListener("drop", (e) => {
      e.preventDefault();
      col.classList.remove("is-over");
      const cid = e.dataTransfer.getData("text/plain");
      if (byId[cid] && byId[cid].stage !== col.dataset.stage) save(cid, { stage: col.dataset.stage });
    });
  });

  const edit = el.querySelector("[data-edit]");
  if (!edit) return;
  const cid = edit.dataset.edit;
  const c = byId[cid];
  edit.querySelector("[data-close]").addEventListener("click", () => { st.open = null; ctx.render(); });
  edit.querySelector("[data-save]").addEventListener("click", () => {
    const f = (k) => edit.querySelector(`[data-f="${k}"]`);
    save(cid, { stage: f("stage").value, pinned: f("pinned").checked, note: f("note").value,
                next_step: f("next_step").value, next_step_at: f("next_step_at").value || null }, "Saved");
  });
  edit.querySelector("[data-add]")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try { ctx.set(await api.addWebFind(d.id, cid)); toast(`${c.name} added to HubDrive`); }
    catch (err) { btn.disabled = false; toast(err.message, "error"); }
  });
  edit.querySelector("[data-remove-contact]")?.addEventListener("click", async (e) => {
    const sid = e.currentTarget.dataset.removeContact;
    const reason = await askReason(`The contact email of ${c.name} is removed, and HubDrive won't look it up again.`,
      { title: "Remove the email — why?", action: "Remove", suggestions: ["The startup asked us to", "Wrong address", "Person left the company"] });
    if (!reason) return;
    try { await api.removeContact(sid, reason); ctx.set(await api.useCase(d.id)); toast("Removed"); }
    catch (err) { toast(err.message, "error"); }
  });
  edit.querySelector("[data-draft]")?.addEventListener("click", () => openDraft(d, c, ctx));
  edit.querySelector("[data-board-onepager]")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    try {
      await api.createOnePagersFromDb({ startup_ids: [c.startup_id], draft_lang: "de", paid_search: false });
      toast(`Creating the one-pager for ${c.name} — about 2–3 minutes`);
      ctx.set(await api.useCase(d.id));
    } catch (err) { btn.disabled = false; toast(err.message, "error"); }
  });
}

/* ── The first email: a draft the person sends themselves ───────────────── */

async function openDraft(d, c, ctx) {
  let lang = "de";
  let namePartner = false;
  const dlg = document.createElement("dialog");
  dlg.className = "reason-dialog draft-dialog";
  document.body.appendChild(dlg);

  async function load() {
    let x;
    try { x = await api.outreachDraft(d.id, c.id, lang, namePartner); }
    catch (err) { toast(err.message, "error"); dlg.close(); return; }
    dlg.innerHTML = `
      <div class="stack" style="gap:12px">
        <div class="row wrap" style="gap:8px;align-items:center">
          <div class="card__title" style="font-size:15px">First email to ${esc(c.name)}</div>
          <span style="flex:1"></span>
          <div class="row" role="group" aria-label="Language">
            ${["de", "en"].map((l) => `<button class="btn btn--sm ${l === lang ? "btn--primary" : "btn--ghost"}" data-lang="${l}">${l.toUpperCase()}</button>`).join("")}
          </div>
        </div>
        <label class="row" style="gap:6px;font-size:13px">
          <input type="checkbox" id="draft-partner" ${namePartner ? "checked" : ""} ${d.partner ? "" : "disabled"}>
          Name the partner${d.partner ? ` <span class="dim">(${esc(d.partner)})</span>` : ` <span class="dim">— no partner entered</span>`}
        </label>
        <div class="stack" style="gap:4px">
          <span class="field__label">To</span>
          ${x.to ? `<div><span class="board__mail">${esc(x.to)}</span>
              ${x.contact_source_url ? ` <a class="dim" href="${esc(x.contact_source_url)}" target="_blank" rel="noopener">source page ↗</a>` : ""}</div>`
            : x.contact_status === "none" ? `<div><strong>None published</strong> <span class="dim">— never guessed. Use their contact form or LinkedIn.</span></div>`
            : `<div class="dim">No address yet — “Find contact emails” on the board looks it up.</div>`}
        </div>
        <label class="stack" style="gap:4px"><span class="field__label">Subject</span>
          <input class="input" id="draft-subject" value="${esc(x.subject)}"></label>
        <label class="stack" style="gap:4px"><span class="field__label">Text</span>
          <textarea class="textarea" id="draft-body" style="min-height:260px;font-size:13px;line-height:1.5">${esc(x.body)}</textarea></label>
        <details class="stack">
          <summary class="dim" style="cursor:pointer;font-size:12.5px">Template for this use case</summary>
          <div class="dim" style="font-size:12px;margin:6px 0">Placeholders: ${x.placeholders.map(esc).join(" ")}</div>
          <input class="input" id="tpl-subject" value="${esc(x.template.subject)}" style="margin-bottom:6px">
          <textarea class="textarea" id="tpl-body" style="min-height:200px;font-size:12.5px">${esc(x.template.body)}</textarea>
          <button class="btn btn--sm" id="tpl-save" style="margin-top:6px">Save template (${lang.toUpperCase()})</button>
        </details>
        <div class="dim" style="font-size:12px">HubDrive only writes the draft. You send it yourself.</div>
        <div class="row wrap" style="justify-content:flex-end;gap:8px">
          <button class="btn btn--ghost btn--sm" id="draft-cancel">Close</button>
          <button class="btn btn--sm" id="draft-copy">Copy text</button>
          <a class="btn btn--primary btn--sm" id="draft-mail" href="${esc(x.mailto)}">Open in mail program</a>
        </div>
      </div>`;
    dlg.querySelectorAll("[data-lang]").forEach((b) => b.addEventListener("click", () => { lang = b.dataset.lang; load(); }));
    dlg.querySelector("#draft-partner").addEventListener("change", (e) => { namePartner = e.target.checked; load(); });
    dlg.querySelector("#draft-cancel").addEventListener("click", () => dlg.close());
    const current = () => ({ subject: dlg.querySelector("#draft-subject").value, body: dlg.querySelector("#draft-body").value });
    const sync = () => {
      const { subject, body } = current();
      dlg.querySelector("#draft-mail").href = `mailto:${encodeURIComponent(x.to)}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
    };
    dlg.querySelector("#draft-subject").addEventListener("input", sync);
    dlg.querySelector("#draft-body").addEventListener("input", sync);
    dlg.querySelector("#draft-copy").addEventListener("click", async () => {
      const { subject, body } = current();
      try { await navigator.clipboard.writeText(`${subject}\n\n${body}`); toast("Copied"); }
      catch { return toast("Couldn't copy — your browser blocked the clipboard", "error"); }
      markContacted();
    });
    dlg.querySelector("#draft-mail").addEventListener("click", () => setTimeout(markContacted, 400));
    dlg.querySelector("#tpl-save").addEventListener("click", async () => {
      try {
        await api.saveOutreach(d.id, { [lang]: { subject: dlg.querySelector("#tpl-subject").value, body: dlg.querySelector("#tpl-body").value } });
        toast("Template saved for this use case");
        load();
      } catch (err) { toast(err.message, "error"); }
    });
  }

  let asked = false;
  async function markContacted() {
    if (asked || !["found", "shortlisted"].includes(c.stage)) return;
    asked = true;
    if (!window.confirm(t(`Mark ${c.name} as contacted?`))) return;
    try { ctx.set(await api.editCandidate(d.id, c.id, { stage: "contacted" })); toast(`${c.name} marked contacted`); }
    catch (err) { toast(err.message, "error"); }
  }

  dlg.addEventListener("close", () => dlg.remove());
  dlg.showModal();
  await load();
}

/* ── Timeline ──────────────────────────────────────────────────────────── */

export function timelineText(e, stageLabel) {
  const x = e.detail || {};
  switch (e.kind) {
    case "created": return "Request pasted";
    case "understood": return `Read into ${x.areas} need(s)`;
    case "edited": return "Needs or rules edited";
    case "searched": return `Searched our startups — ${Object.entries(x.counts || {}).map(([k, v]) => `${v} ${k}`).join(", ")}`;
    case "web_planned": return `Web queries written for “${x.area}” (${x.queries}, ${x.blocked} blocked)`;
    case "web_query": return `Sent to ${x.service}: “${x.query}” (${x.results} results)`;
    case "web_searched": return `Web search for “${x.area}”: ${x.found} found on ${x.pages} pages`;
    case "added_to_hubdrive": return `${x.name} added to HubDrive`;
    case "stage": return `${x.name}: ${stageLabel(x.from)} → ${stageLabel(x.to)}`;
    case "pinned": return `${x.name} pinned to Top 3`;
    case "unpinned": return `${x.name} removed from Top 3`;
    case "note": return `${x.name}: note “${(x.note || "").slice(0, 80)}”`;
    case "next_step": return `${x.name}: next step ${x.at ? x.at + " · " : ""}${x.step || "cleared"}`;
    case "contacts_requested": return `Contact emails looked up for ${x.startups}`;
    case "nightly_found": return `${x.added} new startup(s) found by the nightly search`;
    case "closed": return "Use case closed";
    case "open": return "Use case reopened";
    default: return e.kind;
  }
}
