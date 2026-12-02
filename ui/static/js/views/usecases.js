/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Use cases (Ask HubDrive U3)
   Every partner request at a glance, grouped by partner: how far each is
   (startups per stage), the Top 3, and next steps due. A row opens the
   request's board (#/ask?id=…&tab=board).
   ══════════════════════════════════════════════════════════════════════════ */

import { api, esc } from "../api.js";
import { locale } from "../i18n.js";

const ORDER = ["shortlisted", "contacted", "replied", "meeting", "presented", "won", "declined"];

function row(u, labels) {
  const stages = ORDER.filter((k) => u.stages[k]).map((k) =>
    `<span class="chip chip--xs">${esc(labels[k] || k)} ${u.stages[k]}</span>`).join(" ");
  return `
    <a class="uc-row ${u.closed ? "is-closed" : ""}" href="#/ask?id=${u.id}&tab=board">
      <div>
        <div class="uc-row__title">${esc(u.title || "Request")}</div>
        <div class="dim" style="font-size:12px">${esc(u.created_by || "")} · ${new Date(u.created_at + "Z").toLocaleDateString(locale)}
          ${u.closed ? " · closed" : ""}</div>
      </div>
      <div class="row wrap" style="gap:4px">
        ${stages || `<span class="dim" style="font-size:12.5px">${u.status === "done" ? `${u.startups} fits found, none shortlisted yet` : "Not searched yet"}</span>`}
      </div>
      <div class="row" style="gap:6px;justify-content:flex-end">
        ${u.pinned ? `<span class="chip chip--brand chip--xs">Top 3 · ${u.pinned}</span>` : ""}
        ${u.due ? `<span class="chip chip--warning chip--xs">${u.due} next step${u.due === 1 ? "" : "s"} due</span>` : ""}
      </div>
    </a>`;
}

export default {
  title: "Use cases",
  async mount(el) {
    let showClosed = false;
    let data;
    try { data = await api.useCases(); }
    catch (err) { el.innerHTML = `<div class="card ask__error">${esc(err.message)}</div>`; return; }
    const labels = Object.fromEntries((data.stages || []).map((s) => [s.key, s.label]));

    function render() {
      const list = data.use_cases.filter((u) => showClosed || !u.closed);
      const groups = {};
      for (const u of list) (groups[u.partner || "No partner entered"] ||= []).push(u);
      const closed = data.use_cases.filter((u) => u.closed).length;
      el.innerHTML = `
        <div class="stack" style="gap:16px">
          <div class="row wrap" style="gap:10px;align-items:center">
            <div style="flex:1;min-width:200px" class="dim">Every partner request, and how far each one is. Open one to work its board.</div>
            ${closed ? `<label class="row" style="gap:6px;font-size:13px"><input type="checkbox" id="uc-closed" ${showClosed ? "checked" : ""}> Show ${closed} closed</label>` : ""}
            <a class="btn btn--primary btn--sm" href="#/ask">New request</a>
          </div>
          ${Object.keys(groups).length ? Object.entries(groups).map(([partner, rows]) => `
            <section class="stack" style="gap:8px">
              <span class="ask__label">${esc(partner)}</span>
              <div class="uc-list">${rows.map((u) => row(u, labels)).join("")}</div>
            </section>`).join("")
          : `<div class="card dim">No use cases yet. <a href="#/ask">Paste a partner request</a> to start one.</div>`}
        </div>`;
      el.querySelector("#uc-closed")?.addEventListener("change", (e) => { showClosed = e.target.checked; render(); });
    }
    render();
  },
};
