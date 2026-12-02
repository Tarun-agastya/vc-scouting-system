/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Activity: who changed what (24 Nov 2026, owner)
   Every edit with old and new value, every delete with its reason, every
   restore — with the person's name (api/routes/activity.py). What OTHER
   people did since you last opened this page is flagged "New" and counted
   on the sidebar badge; opening the page marks it seen.
   ══════════════════════════════════════════════════════════════════════════ */

import { api, fmt, esc } from "../api.js";
import { navigate } from "../router.js";
import { locale } from "../i18n.js";

const ACTION_CHIP = {
  edited: "", deleted: "chip--danger", restored: "chip--brand", "removed for good": "chip--danger",
};

/** The API sends UTC without a "Z" (like fmt.dateTime expects). */
const utc = (iso) => new Date(iso.endsWith("Z") ? iso : iso + "Z");

function day(iso) {
  const d = utc(iso);
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const diff = Math.round((today - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
  if (diff === 0) return "Today";
  if (diff === 1) return "Yesterday";
  return d.toLocaleDateString(locale, { weekday: "long", day: "numeric", month: "long" });
}

function time(iso) {
  return utc(iso).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
}

export default {
  title: "Activity",

  mount(el) {
    const state = { tab: "changes", who: "", automatic: false, data: null, requests: null };

    async function load() {
      try {
        if (state.tab === "changes") {
          state.data = await api.activity({ who: state.who, automatic: state.automatic ? "true" : "", limit: 300 });
        } else {
          state.requests = (await api.activityRequests({ who: state.who, limit: 400 })).requests;
        }
      } catch (err) {
        el.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
        return;
      }
      render();
    }

    function eventRow(e) {
      const target = e.kind === "startup" && e.action !== "deleted" && e.action !== "removed for good"
        ? `<a href="#/browse?q=${encodeURIComponent(e.target)}">${esc(e.target)}</a>`
        : `<strong>${esc(e.target)}</strong>`;
      let what = "";
      if (e.action === "edited") {
        what = `<span class="dim">${esc(e.field.replace(/_/g, " "))}:</span>
          ${e.old ? `<span class="dim" style="text-decoration:line-through">${esc(e.old)}</span> →` : `<span class="dim">(empty) →</span>`}
          ${e.new ? esc(e.new) : `<span class="dim">(empty)</span>`}
          ${e.how ? `<span class="dim" style="font-size:11px"> · ${esc(e.how)}</span>` : ""}`;
      } else if (e.action === "deleted") {
        what = `<span class="dim">Reason:</span> ${esc(e.reason, "—")}${e.status === "trashed" ? ` <a href="#/trash" style="font-size:11px">in the Trash</a>` : ""}`;
      }
      return `
        <div class="activity__row ${e.new ? "is-new" : ""}">
          <span class="activity__time dim">${time(e.at)}</span>
          <div class="activity__body">
            <div class="row wrap" style="gap:6px">
              <span class="activity__who">${esc(e.who)}</span>
              <span class="chip ${ACTION_CHIP[e.action] || ""}" style="font-size:11px">${esc(e.action)}</span>
              ${e.kind !== "startup" ? `<span class="dim" style="font-size:12px">${esc(e.kind.replace(/_/g, " "))}</span>` : ""}
              ${target}
              ${e.new ? `<span class="chip chip--warning" style="font-size:10.5px">New</span>` : ""}
            </div>
            ${what ? `<div class="activity__what">${what}</div>` : ""}
          </div>
        </div>`;
    }

    function render() {
      const d = state.data;
      const people = d?.people || [];
      let body = "";
      if (state.tab === "changes") {
        const events = d?.events || [];
        const fresh = events.filter((e) => e.new).length;
        const groups = [];
        for (const e of events) {
          const label = day(e.at);
          if (!groups.length || groups[groups.length - 1][0] !== label) groups.push([label, []]);
          groups[groups.length - 1][1].push(e);
        }
        body = `
          ${fresh ? `<div class="card activity__flag"><strong>${fresh} change${fresh === 1 ? "" : "s"} by others since you last looked</strong> — marked “New” below.</div>` : ""}
          ${groups.length ? groups.map(([label, list]) => `
            <div class="card">
              <div class="card__title" style="margin-bottom:6px">${esc(label)}</div>
              ${list.map(eventRow).join("")}
            </div>`).join("")
          : `<div class="empty">No changes${state.who ? ` by ${esc(state.who)}` : ""} yet.</div>`}`;
      } else {
        const rows = state.requests || [];
        body = rows.length ? `
          <div class="card" style="padding:0"><div class="table-wrap"><table class="table">
            <thead><tr><th>When</th><th>Who</th><th>Request</th><th>Result</th></tr></thead>
            <tbody>${rows.map((r) => `<tr>
              <td class="dim" style="white-space:nowrap">${fmt.dateTime(r.at)}</td>
              <td>${esc(r.who)}${r.via === "door" ? ` <span class="dim" style="font-size:11px">(Microsoft sign-in)</span>` : ""}</td>
              <td class="mono" style="font-size:12px">${esc(r.method)} ${esc(r.path)}</td>
              <td class="${r.status >= 400 ? "" : "dim"}">${r.status >= 400 ? `refused (${r.status})` : "done"}</td>
            </tr>`).join("")}</tbody>
          </table></div></div>` : `<div class="empty">No requests yet.</div>`;
      }
      el.innerHTML = `
        <div class="stack activity">
          <div class="card">
            <div class="row wrap" style="gap:10px">
              <div class="row" style="background:var(--surface-2);border-radius:var(--radius-sm);padding:2px">
                <button class="btn btn--sm ${state.tab === "changes" ? "btn--primary" : "btn--ghost"}" data-tab="changes">Changes</button>
                <button class="btn btn--sm ${state.tab === "requests" ? "btn--primary" : "btn--ghost"}" data-tab="requests">Every request</button>
              </div>
              <select class="select" id="a-who" style="max-width:260px">
                <option value="">Everyone</option>
                ${[...new Set([...people, state.who].filter(Boolean))].map((p) => `<option value="${esc(p)}" ${state.who === p ? "selected" : ""}>${esc(p)}</option>`).join("")}
              </select>
              ${state.tab === "changes" ? `<label class="row" style="gap:6px;font-size:13px">
                <input type="checkbox" id="a-auto" ${state.automatic ? "checked" : ""}> Include HubDrive's own changes</label>` : ""}
              <button class="btn btn--ghost btn--sm" id="a-trash" style="margin-left:auto">Open the Trash</button>
            </div>
            <div class="dim" style="font-size:12px;margin-top:10px">${state.tab === "changes"
              ? "Who changed or deleted what. Every change is recorded with the person's name; deletes also need a reason."
              : "Every change request sent to HubDrive, with who sent it — technical, paths only, kept two years."}</div>
          </div>
          ${body}
        </div>`;
      el.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => { state.tab = b.dataset.tab; load(); }));
      el.querySelector("#a-who").addEventListener("change", (e) => { state.who = e.target.value; load(); });
      el.querySelector("#a-auto")?.addEventListener("change", (e) => { state.automatic = e.target.checked; load(); });
      el.querySelector("#a-trash").addEventListener("click", () => navigate("#/trash"));
    }

    el.innerHTML = `<div class="row" style="padding:16px;gap:8px"><span class="spinner"></span><span class="dim">Loading…</span></div>`;
    // Show this visit's "New" marks, then mark them seen so the badge clears.
    load().then(() => api.activitySeen()).then(() => {
      const badge = document.getElementById("nav-activity-count");
      if (badge) badge.classList.add("hidden");
    }).catch(() => {});
  },
};
