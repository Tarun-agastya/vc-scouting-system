/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Trash
   Everything deleted in HubDrive, for 30 days (processing/trash.py,
   24 Nov 2026): who deleted it, why, and a Restore button for anyone.
   Removing something for good is the owner's ([data-owner-only]; the API
   refuses it for others too). The nightly job empties items past 30 days.
   ══════════════════════════════════════════════════════════════════════════ */

import { api, fmt, esc } from "../api.js";
import { toast, confirmAction, navigate } from "../router.js";

const STATUS_TABS = [["trashed", "In the Trash"], ["restored", "Restored"], ["purged", "Removed for good"]];
const OPEN_IN = {      // where a restored thing lives
  startup: (it) => `#/browse?q=${encodeURIComponent(it.name)}`,
  regional_company: () => "#/regional",
  one_pager: () => "#/onepager",
  web_source: () => "#/sources", rss_feed: () => "#/sources", theme: () => "#/sources",
};

function daysLeft(iso) {
  const ms = new Date(iso.endsWith("Z") ? iso : iso + "Z") - Date.now();
  return Math.max(0, Math.ceil(ms / 86400000));
}

export default {
  title: "Trash",

  mount(el) {
    const state = { status: "trashed", kind: "", q: "", items: null, keepDays: 30, busy: false };

    async function load() {
      try {
        const res = await api.listTrash(state.status);
        state.items = res.items;
        state.keepDays = res.keep_days;
      } catch (err) {
        el.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
        return;
      }
      render();
    }

    function visible() {
      const q = state.q.trim().toLowerCase();
      return (state.items || []).filter((it) =>
        (!state.kind || it.kind === state.kind) &&
        (!q || `${it.name} ${it.reason} ${it.deleted_by} ${it.summary}`.toLowerCase().includes(q)));
    }

    function render() {
      const items = visible();
      const kinds = [...new Map((state.items || []).map((it) => [it.kind, it.kind_label])).entries()];
      const inTrash = state.status === "trashed";
      el.innerHTML = `
        <div class="stack">
          <div class="card">
            <div class="row wrap" style="gap:10px">
              <div class="row" style="background:var(--surface-2);border-radius:var(--radius-sm);padding:2px">
                ${STATUS_TABS.map(([v, l]) => `<button class="btn btn--sm ${state.status === v ? "btn--primary" : "btn--ghost"}" data-status="${v}">${l}</button>`).join("")}
              </div>
              <select class="select" id="t-kind" style="max-width:190px">
                <option value="">Everything</option>
                ${kinds.map(([k, l]) => `<option value="${esc(k)}" ${state.kind === k ? "selected" : ""}>${esc(l)}</option>`).join("")}
              </select>
              <input class="input grow" id="t-q" placeholder="Search name, reason or person" value="${esc(state.q)}" style="min-width:200px">
              ${inTrash ? `<button data-owner-only class="btn btn--danger btn--sm" id="t-empty" ${state.items?.length ? "" : "disabled"}>Empty Trash</button>` : ""}
            </div>
            <div class="dim" style="font-size:12px;margin-top:10px">
              ${inTrash
                ? `Deleted things stay here ${state.keepDays} days, then go for good. Anyone can restore; only the owner can remove something for good.`
                : state.status === "restored" ? "Put back from the Trash, and by whom." : "Gone for good — the record of who deleted it, and why, stays."}
            </div>
          </div>
          ${items.length ? `
          <div class="card" style="padding:0">
            <div class="table-wrap">
              <table class="table trash-table">
                <thead><tr><th>What</th><th>Deleted by</th><th>Reason</th><th>When</th><th></th></tr></thead>
                <tbody>
                  ${items.map((it) => `
                    <tr data-id="${esc(it.id)}">
                      <td>
                        <span class="chip" style="font-size:11px">${esc(it.kind_label)}</span>
                        <strong style="margin-left:6px">${esc(it.name)}</strong>
                        ${it.summary ? `<div class="dim trash-table__sub">${esc(it.summary)}</div>` : ""}
                      </td>
                      <td>${esc(it.deleted_by)}</td>
                      <td class="trash-table__reason">${esc(it.reason, "—")}</td>
                      <td class="dim" style="white-space:nowrap">
                        ${fmt.dateTime(it.deleted_at)}
                        <div style="font-size:11px">${it.status === "trashed" ? `${daysLeft(it.expires_at)} days left`
                          : it.status === "restored" ? `restored by ${esc(it.restored_by)}` : `removed by ${esc(it.purged_by)}`}</div>
                      </td>
                      <td style="white-space:nowrap;text-align:right">
                        ${it.status === "trashed" ? `
                          <button class="btn btn--sm" data-restore="${esc(it.id)}">↩ Restore</button>
                          <button data-owner-only class="btn btn--ghost btn--sm" data-purge="${esc(it.id)}" title="Remove for good — cannot be undone">Delete forever</button>`
                        : it.status === "restored" && OPEN_IN[it.kind] ? `<button class="btn btn--ghost btn--sm" data-open="${esc(it.id)}">Open</button>` : ""}
                      </td>
                    </tr>`).join("")}
                </tbody>
              </table>
            </div>
          </div>` : `<div class="empty">${state.items?.length ? "Nothing matches." : inTrash ? "The Trash is empty." : "Nothing here yet."}</div>`}
        </div>`;
      wire();
    }

    function wire() {
      el.querySelectorAll("[data-status]").forEach((b) => b.addEventListener("click", () => {
        state.status = b.dataset.status; state.items = null; load();
      }));
      el.querySelector("#t-kind").addEventListener("change", (e) => { state.kind = e.target.value; render(); });
      const q = el.querySelector("#t-q");
      q.addEventListener("input", () => {
        state.q = q.value;
        const pos = q.selectionStart;
        render();
        const again = el.querySelector("#t-q"); again.focus(); again.setSelectionRange(pos, pos);
      });
      const byId = (id) => state.items.find((it) => it.id === id);
      el.querySelectorAll("[data-restore]").forEach((b) => b.addEventListener("click", async () => {
        if (state.busy) return;
        const it = byId(b.dataset.restore);
        state.busy = true; b.disabled = true; b.textContent = "Restoring…";
        try {
          await api.restoreTrash(it.id);
          toast(`Restored "${it.name}"`, "ok", OPEN_IN[it.kind] ? () => navigate(OPEN_IN[it.kind](it)) : undefined);
        } catch (err) { toast(`Couldn't restore "${it.name}": ${err.message}`, "error"); }
        state.busy = false;
        load();
      }));
      el.querySelectorAll("[data-purge]").forEach((b) => b.addEventListener("click", async () => {
        const it = byId(b.dataset.purge);
        if (!confirmAction(`Remove "${it.name}" for good? This cannot be undone.`)) return;
        try { await api.purgeTrash(it.id); toast(`"${it.name}" removed for good`); }
        catch (err) { toast(err.message, "error"); }
        load();
      }));
      el.querySelectorAll("[data-open]").forEach((b) => b.addEventListener("click", () => {
        const it = byId(b.dataset.open);
        navigate(OPEN_IN[it.kind](it));
      }));
      el.querySelector("#t-empty")?.addEventListener("click", async () => {
        const n = state.items.length;
        if (!confirmAction(`Empty the Trash? ${n} item${n === 1 ? "" : "s"} will be removed for good. This cannot be undone.`)) return;
        try { const r = await api.emptyTrash(); toast(`Trash emptied — ${r.purged} removed for good`); }
        catch (err) { toast(err.message, "error"); }
        load();
      });
    }

    el.innerHTML = `<div class="row" style="padding:16px;gap:8px"><span class="spinner"></span><span class="dim">Loading…</span></div>`;
    load();
  },
};
