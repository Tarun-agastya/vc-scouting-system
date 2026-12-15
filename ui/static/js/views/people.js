/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — People (admins only; Dec 2026)
   Who may sign in to HubDrive (processing/accounts.py). An admin adds
   someone and gets a one-time link to send them; the person chooses a
   password and connects their phone there. Reset gives a new link (lost
   phone, forgotten password, locked out); Remove takes them off the list
   and ends their sign-in at once. HubDrive always keeps one admin.
   ══════════════════════════════════════════════════════════════════════════ */

import { api, fmt, esc } from "../api.js";
import { toast, askReason, confirmAction } from "../router.js";

const STATUS = {
  active: ["Active", "chip--brand"],
  invited: ["Invited", ""],
  "link expired": ["Link expired", "chip--warning"],
  locked: ["Locked", "chip--danger"],
};

export default {
  title: "People",

  mount(el) {
    const state = { people: null, me: null, link: null, inviteDays: 7, sessionDays: 7, busy: false };

    async function load() {
      try {
        const [res, me] = await Promise.all([api.people(), api.whoami()]);
        state.people = res.people;
        state.inviteDays = res.invite_days;
        state.sessionDays = res.session_days;
        state.me = me;
      } catch (err) {
        el.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
        return;
      }
      render();
    }

    function linkCard() {
      if (!state.link) return "";
      return `
        <div class="card stack people-link" style="gap:10px">
          <div class="card__title">One-time link for ${esc(state.link.email)}</div>
          <div class="dim" style="font-size:12px">Send it to them yourself (Teams or email). It works for ${state.inviteDays} days and only once.
            They choose their password there. This link is not shown again.</div>
          <div class="row" style="gap:8px">
            <input class="input mono" id="p-link" readonly value="${esc(state.link.url)}">
            <button class="btn btn--primary btn--sm" id="p-copy">Copy</button>
            <button class="btn btn--ghost btn--sm" id="p-link-done">Done</button>
          </div>
        </div>`;
    }

    function render() {
      const rows = state.people || [];
      el.innerHTML = `
        <div class="stack">
          <div class="card">
            <div class="card__head"><div class="card__title">Add someone</div>
              <div class="card__hint">Only people on this list can sign in.</div></div>
            <form class="row wrap" id="p-add" style="gap:10px;align-items:flex-end">
              <label class="field grow" style="min-width:220px"><span class="field__label">Email</span>
                <input class="input" name="email" type="email" required placeholder="name@company.de"></label>
              <label class="field grow" style="min-width:160px"><span class="field__label">Name</span>
                <input class="input" name="name" placeholder="Optional"></label>
              <label class="field"><span class="field__label">Role</span>
                <select class="select" name="role"><option value="member">Member</option><option value="admin">Admin</option></select></label>
              <button class="btn btn--primary" type="submit">Add and get link</button>
            </form>
            <div class="dim" style="font-size:12px;margin-top:10px">
              Members search, work on boards and move things to the Trash with a reason.
              Admins also manage this list and remove things from the Trash for good.
              A sign-in lasts ${state.sessionDays} days on one browser.
            </div>
          </div>
          ${linkCard()}
          <div class="card" style="padding:0">
            <div class="table-wrap">
              <table class="table">
                <thead><tr><th>Person</th><th>Role</th><th>Status</th><th>Last sign-in</th><th></th></tr></thead>
                <tbody>
                  ${rows.map((p) => {
                    const [label, cls] = STATUS[p.status] || [p.status, ""];
                    const me = state.me && p.email === state.me.name;
                    return `
                    <tr data-id="${esc(p.id)}">
                      <td><strong>${esc(p.name || p.email)}</strong>${me ? ` <span class="dim" style="font-size:11px">(you)</span>` : ""}
                        ${p.name ? `<div class="dim" style="font-size:12px">${esc(p.email)}</div>` : ""}</td>
                      <td><select class="select" data-role-of="${esc(p.id)}" style="max-width:120px">
                        <option value="member" ${p.role === "member" ? "selected" : ""}>Member</option>
                        <option value="admin" ${p.role === "admin" ? "selected" : ""}>Admin</option></select></td>
                      <td><span class="chip ${cls}" style="font-size:11px">${esc(label)}</span>
                        ${p.status === "invited" ? `<div class="dim" style="font-size:11px;margin-top:3px">link until ${fmt.date(p.invite_expires_at)}</div>` : ""}</td>
                      <td class="dim" style="white-space:nowrap">${p.last_signin_at ? fmt.dateTime(p.last_signin_at) : "never"}</td>
                      <td style="white-space:nowrap;text-align:right">
                        ${p.status === "locked" ? `<button class="btn btn--sm btn--primary" data-unlock="${esc(p.id)}" title="3 wrong passwords locked this account. Unlocking keeps their password.">Unlock</button>` : ""}
                        <button class="btn btn--sm" data-reset="${esc(p.id)}" title="New password — gives a new one-time link">Reset sign-in</button>
                        <button class="btn btn--ghost btn--sm" data-remove="${esc(p.id)}">Remove</button>
                      </td>
                    </tr>`;
                  }).join("")}
                </tbody>
              </table>
            </div>
          </div>
        </div>`;
      wire();
    }

    const byId = (id) => state.people.find((p) => p.id === id);

    async function act(work) {
      if (state.busy) return;
      state.busy = true;
      try { await work(); } catch (err) { toast(err.message, "error"); }
      state.busy = false;
      await load();
    }

    function wire() {
      const form = el.querySelector("#p-add");
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        act(async () => {
          const res = await api.addPerson(form.email.value, form.name.value, form.role.value);
          state.link = { email: res.person.email, url: res.link };
          toast(`Added ${res.person.email}. Send them the link.`);
        });
      });
      const copy = el.querySelector("#p-copy");
      if (copy) {
        copy.addEventListener("click", async () => {
          const input = el.querySelector("#p-link");
          try { await navigator.clipboard.writeText(input.value); toast("Link copied"); }
          catch { input.select(); toast("Press ⌘C to copy the selected link"); }
        });
        el.querySelector("#p-link-done").addEventListener("click", () => { state.link = null; render(); });
      }
      el.querySelectorAll("[data-role-of]").forEach((sel) => sel.addEventListener("change", () => {
        const p = byId(sel.dataset.roleOf);
        act(async () => {
          await api.setRole(p.id, sel.value);
          toast(`${p.email} is now ${sel.value === "admin" ? "an admin" : "a member"}`);
        });
      }));
      el.querySelectorAll("[data-unlock]").forEach((b) => b.addEventListener("click", () => {
        const p = byId(b.dataset.unlock);
        act(async () => {
          await api.unlockPerson(p.id);
          toast(`${p.email} can sign in again`);
        });
      }));
      el.querySelectorAll("[data-reset]").forEach((b) => b.addEventListener("click", () => {
        const p = byId(b.dataset.reset);
        if (!confirmAction(`Reset ${p.email}'s sign-in? Their password stops working, `
          + "they are signed out everywhere, and you get a new link to send them.")) return;
        act(async () => {
          const res = await api.resetPerson(p.id);
          state.link = { email: p.email, url: res.link };
        });
      }));
      el.querySelectorAll("[data-remove]").forEach((b) => b.addEventListener("click", async () => {
        const p = byId(b.dataset.remove);
        const reason = await askReason(`Take ${p.email} off the list? They can't sign in any more, and are signed out at once.`,
          { title: "Remove from HubDrive — why?", action: "Remove", suggestions: ["Left the team", "No longer needs access", "Added by mistake"],
            note: "Their name stays on what they changed. To let them back in, add them again." });
        if (!reason) return;
        act(async () => {
          await api.removePerson(p.id, reason);
          toast(`${p.email} can no longer sign in`);
        });
      }));
    }

    load();
  },
};
