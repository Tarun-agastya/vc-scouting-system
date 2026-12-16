/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Review Inbox
   The pipeline never auto-merges or auto-overwrites; every staged change
   waits here. Two-pane triage (list + detail) with keyboard shortcuts:
   j/k navigate, a approve, r reject — fast review of a growing queue.

   Phase Y (5 Aug): field_update reviews are shown ONE ROW PER STARTUP
   (grouped by master_id via GET /reviews/grouped), since a single startup
   re-sighted across ingestion runs could otherwise show up dozens of times
   (Bliro 11x, Omegga/Alqem 18x each). possible_duplicate/anomaly reviews
   are genuine distinct pairs and stay ungrouped, in the flat /reviews list.

   27 Oct 2026: possible duplicates are now ALSO one row per company (GET
   /reviews/duplicate-groups) — every copy a column, a pick per field, one
   merge for all of them. Every row of every kind can be selected; the bulk
   toolbar approves, rejects or deletes any mix (POST /reviews/entries/bulk).
   ══════════════════════════════════════════════════════════════════════════ */

import { api, fmt, esc } from "../api.js";
import { toast, confirmAction, askReason, poll, getRecentBatches, changed, forget } from "../router.js";
import { wireSelection, clearOnEscape, nameList } from "../selection.js";

const RISK = {
  high:    { mark: "🔴", label: "Conflict", chip: "chip--danger" },
  low:     { mark: "🟡", label: "New info", chip: "chip--warning" },
  anomaly: { mark: "⚠️", label: "Anomaly", chip: "chip--warning" },
  none:    { mark: "⚪", label: "—", chip: "" },
};
const TYPE_LABEL = { field_update: "Field change", possible_duplicate: "Possible duplicate", anomaly: "Anomaly",
                     legitimacy_check: "Is this a startup?" };
const PROFILE_FIELDS = ["name", "description", "website", "city", "country", "funding_stage", "founded_year", "industry"];

function debounce(fn, ms) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}

function rowLabel(entry) {
  if (entry.kind === "dupgroup") {
    return `${esc(entry.master_name)} <span class="dim">· ${entry.record_count} copies</span>`;
  }
  if (entry.kind === "group") {
    const fieldCount = Object.keys(entry.fields || {}).length;
    return `${esc(entry.master_name)} <span class="dim">· ${entry.review_count} change${entry.review_count === 1 ? "" : "s"} across ${fieldCount} field${fieldCount === 1 ? "" : "s"}</span>`;
  }
  if (entry.review_type === "legitimacy_check") return esc(entry.master_name);
  return `${esc(entry.incoming_name)} <span class="dim">~ ${esc(entry.master_name)}</span>`;
}

export default {
  title: "Review Inbox",

  mount(el, params = {}) {
    const PAGE_SIZE = 200;
    const state = {
      status: "pending", type: "", risk: "", q: "", evidenceLevel: "",
      runId: params.run_id || "", // Phase Q2: batch filter — either deep-linked from Browse or picked below
      reviews: [], selectedId: null, busy: false,
      selectedIds: new Set(), // Phase Q4: bulk-select for approve/reject, cleared on any filter change — singles only
      groupTotals: { total_groups: 0, total_reviews: 0 }, // Phase Y: for the KPI strip
      // Phase Z-4: pagination past the first PAGE_SIZE rows — the "primary"
      // list is groups when field_update rows are shown (the dominant case,
      // and the one Z-4 was built to unblock), else singles. A merged
      // groups+singles view (no type filter) paginates groups only, since
      // singles' own total is small enough to sit comfortably on one page —
      // narrow the type filter to page through singles specifically.
      offset: 0, primaryTotal: 0,
      // True while a sub-screen (the field-by-field merge table) owns the
      // detail pane, so the background poll's repaint leaves it alone.
      detailLocked: false,
    };

    el.innerHTML = `
      <div class="stack">
        <div id="cleanup-card"></div>
        <div id="fullcheck-card"></div>
        <div id="agent-card"></div>
        <div id="resolver-card"></div>
        <div class="kpis" id="counts"></div>
        <div class="row wrap" id="type-tabs" style="gap:6px"></div>
        <div id="blocked-box"></div>
        <div id="rejected-box"></div>
        <div class="card">
          <div class="row wrap" style="gap:8px">
            <input class="input" id="f-q" placeholder="Filter by company…" style="max-width:200px" value="${esc(state.q)}">
            <select class="select" id="f-status" style="max-width:150px">
              <option value="pending">Pending</option>
              <option value="approved">Approved</option>
              <option value="rejected">Rejected</option>
              <option value="deleted">Deleted</option>
            </select>
            <select class="select" id="f-type" style="max-width:190px">
              <option value="">All types</option>
              <option value="field_update">Field change</option>
              <option value="possible_duplicate">Possible duplicate</option>
              <option value="anomaly">Anomaly</option>
              <option value="legitimacy_check">Is this a startup?</option>
            </select>
            <select class="select" id="f-risk" style="max-width:150px">
              <option value="">All risk levels</option>
              <option value="high">🔴 Conflict</option>
              <option value="low">🟡 New info</option>
              <option value="anomaly">⚠️ Anomaly</option>
            </select>
            <select class="select" id="f-evidence" style="max-width:190px" title="possible_duplicate/anomaly reviews where BOTH sides have no description and no website">
              <option value="">All evidence levels</option>
              <option value="minimal">⬜ Minimal evidence (bare stubs)</option>
              <option value="normal">Has real evidence</option>
            </select>
            <span class="dim" style="margin-left:auto;font-size:12px">j/k navigate · a approve · r reject</span>
          </div>
          <div class="row wrap" style="gap:8px;margin-top:8px" id="batch-row"></div>
        </div>
        <div id="queue-actions"></div>
        <div id="bulk-toolbar"></div>
        <div class="inbox-grid" id="inbox-grid" style="align-items:start">
          <div class="card" id="review-list" style="padding:0;max-height:70vh;overflow-y:auto"></div>
          <div class="card" id="review-detail" style="min-width:0"></div>
        </div>
        <div class="row" id="pagination" style="gap:8px;justify-content:center"></div>
      </div>`;

    const resolverCardEl = el.querySelector("#resolver-card");
    const cleanupEl = el.querySelector("#cleanup-card");

    /* "Clear up with ChatGPT" (15 Dec 2026): one click runs every step the
       owner approved on the company GPT (processing/review_cleanup.py) —
       tidy, judge, merge clear duplicates, look up field changes on the
       startups' own sites, check "Is this a startup?". Admins only; every
       merge and applied value can be undone. */
    let cleanupTimer = null, isAdmin = false;
    api.whoami().then((me) => { isAdmin = me.role === "admin"; loadCleanup(); loadFullCheck(); loadAgent(); })
      .catch(() => { loadCleanup(); loadFullCheck(); loadAgent(); });

    function cleanupSummary(res) {
      if (!res) return "";
      if (res.refused) return `Didn't run: ${esc(res.refused)}`;
      const s = res.steps || {};
      const n = (v) => Number(v || 0);
      const left0 = Object.values(res.after || {}).reduce((a, b) => a + b, 0);
      // 15 Dec 2026: seven clicks in a row "did nothing" — ChatGPT had already
      // judged every open question that day. Say so instead of "0 settled".
      if (!n(res.closed)) return `<span>Nothing new to settle: ChatGPT has already judged all ${left0} open questions.</span> <span>What's left needs a person — each one shows ChatGPT's reasoning.</span>`;
      const bits = [`${n(res.closed)} questions settled`];
      if (n(s.merge && s.merge.merged)) bits.push(`${n(s.merge.merged)} duplicates merged`);
      if (n(s.research && s.research.auto_applied)) bits.push(`${n(s.research.auto_applied)} values corrected from own websites`);
      if (n(s["startup?"] && s["startup?"].rejected)) bits.push(`${n(s["startup?"].rejected)} non-startups kept out`);
      if (n(s.agent && s.agent.done)) bits.push(`${n(s.agent.done)} researched and settled by ChatGPT`);
      const left = Object.values(res.after || {}).reduce((a, b) => a + b, 0);
      bits.push(`${left} left for you`);
      return bits.map((b) => `<span>${b}</span>`).join(" · ");
    }

    async function loadCleanup() {
      let st;
      try { st = await api.reviewCleanup(); } catch { cleanupEl.innerHTML = ""; return; }
      const last = st.last;
      const running = last && (last.status === "queued" || last.status === "running");
      const open = Object.values(st.pending || {}).reduce((a, b) => a + b, 0);
      let body;
      if (running) {
        const p = last.progress || {};
        body = `<div class="row" style="gap:10px;align-items:center">
            <span class="spinner"></span>
            <strong>Clearing up with ChatGPT…</strong>
            <span class="dim">${p.step ? `<span>Step ${p.step} of ${p.of}</span> · <span>${esc(p.label || "")}</span>` : "waiting for the worker"}</span>
          </div>`;
      } else {
        const lastLine = last && last.finished_at
          ? `<div class="dim" style="font-size:12px;margin-top:6px"><span>Last clear-up ${fmt.dateTime(last.finished_at)}</span>:
               ${last.status === "failed" ? `<span>failed</span> — ${esc(last.error || "")}` : cleanupSummary(last.result)}</div>` : "";
        const disabled = !st.ready || !isAdmin || open === 0;
        const why = !st.ready ? esc(st.why_not || "") : !isAdmin ? "Only a HubDrive admin can start a clear-up." : open === 0 ? "Nothing is open." : "";
        body = `<div class="row wrap" style="gap:12px;align-items:center">
            <button class="btn btn--primary" id="cleanup-go" ${disabled ? "disabled" : ""} title="${why}">Clear up with ChatGPT</button>
            <span class="dim" style="font-size:12.5px;flex:1;min-width:260px">The company GPT works through all ${open} open questions:
              tidies values written differently, settles what it is sure of, merges clear duplicates,
              looks field changes up on the startups' own websites and checks "Is this a startup?",
              then researches what is still open on the web.
              Every merge and every changed value can be undone.</span>
          </div>${lastLine}`;
      }
      cleanupEl.innerHTML = `<div class="card">${body}</div>`;
      const go = cleanupEl.querySelector("#cleanup-go");
      if (go) go.addEventListener("click", startCleanup);
      clearTimeout(cleanupTimer);
      if (running) cleanupTimer = setTimeout(loadCleanup, 4000);
      else if (cleanupEl.dataset.wasRunning === "1") {
        loadCounts(); loadList(); loadResolverCard(); loadAgent();
        if (last && last.status === "done") toast(`Clear-up finished: ${Number((last.result || {}).closed || 0)} questions settled`);
      }
      cleanupEl.dataset.wasRunning = running ? "1" : "0";
    }

    /* "What ChatGPT did" (16 Dec 2026, plans/AGENTIC_INBOX_PLAN.md A5): every
       action the inbox agent carried out, newest first, with its proof and an
       Undo. People's undos count against it: a kind (merge, rename, set a
       value, move to Kept out) with too many undos pauses itself until an
       admin turns it back on. */
    const agentEl = el.querySelector("#agent-card");
    const AGENT_KINDS = { merge: "Merged", rename: "Renamed", set: "Value set", move_out: "Kept out",
                          keep: "Kept stored value", different: "Different companies", confirm: "Confirmed" };
    let agentKind = "";

    async function loadAgent() {
      let st;
      try { st = await api.agentActions(agentKind); } catch { agentEl.innerHTML = ""; return; }
      if (!st.actions.length && !st.runs.length && !agentKind) { agentEl.innerHTML = ""; return; }
      const run = st.runs[0];
      const rs = (run && run.stats) || {};
      const runLine = run
        ? `<span>Last run ${fmt.dateTime(run.finished_at || run.started_at)}</span>${rs.nightly ? " <span>(nightly)</span>" : ""}:
           <span>${Number(rs.done || 0)} settled</span> · <span>${Number(rs.left || 0)} left for you</span> · $${Number(rs.usd || 0).toFixed(2)}`
        : "";
      const nightly = st.nightly.enabled
        ? `<span>Nightly: on, up to $${Number(st.nightly.usd).toFixed(2)} a night</span>`
        : `<span>Nightly: off</span>`;
      const paused = Object.entries(st.kinds).filter(([, v]) => v.stopped);
      const pausedHtml = paused.map(([k, v]) => `
        <div class="row" style="gap:8px;align-items:center;font-size:12.5px;color:var(--warn, #b45309)">
          <strong>⏸ ${esc(AGENT_KINDS[k] || k)}: <span>paused</span></strong>
          <span>people undid ${v.undone} of the last ${v.counted}</span>
          ${isAdmin ? `<button class="btn btn--sm" data-agent-resume="${esc(k)}">Turn back on</button>` : ""}
        </div>`).join("");
      const undone = st.actions.filter((a) => !a.can_undo).length;
      const rows = st.actions.map((a) => `
        <div class="row" style="gap:8px;font-size:12.5px;align-items:flex-start;padding:4px 0;border-bottom:1px solid var(--line, rgba(127,127,127,.15))">
          <span class="dim" style="min-width:110px">${fmt.dateTime(a.at)}</span>
          <span class="chip" style="font-size:10.5px">${esc(AGENT_KINDS[a.kind] || a.kind)}</span>
          <span style="flex:1;min-width:200px" title="${esc(a.reason || "")}">
            <strong>${esc(a.startup_name || "")}</strong> — ${esc(a.summary || "")}
            ${a.proof_url ? `<br><a class="dim" href="${esc(a.proof_url)}" target="_blank" rel="noopener noreferrer">proof</a>${a.proof_quote ? ` <span class="dim">“${esc(a.proof_quote.slice(0, 140))}”</span>` : ""}` : ""}
          </span>
          ${a.can_undo
            ? `<button class="btn btn--ghost btn--sm" data-agent-undo="${esc(a.id)}">↩ Undo</button>`
            : `<span class="dim">undone${a.undone_by ? ` <span>by</span> ${esc(a.undone_by)}` : ""}</span>`}
        </div>`).join("");
      const filter = `<select id="agent-kind" style="font-size:12px">
          <option value="">All kinds</option>
          ${Object.entries(AGENT_KINDS).map(([k, l]) => `<option value="${k}" ${k === agentKind ? "selected" : ""}>${l}</option>`).join("")}
        </select>`;
      agentEl.innerHTML = `<div class="card" style="padding:10px 16px">
          <details id="agent-list" ${agentEl.dataset.open === "1" ? "open" : ""}>
            <summary style="cursor:pointer;font-size:13px"><strong>🤖 What ChatGPT did</strong>
              <span class="dim">· ${runLine ? `${runLine} · ` : ""}${nightly} · <span>${st.actions.length - undone} can be undone</span></span></summary>
            <div class="dim" style="font-size:12px;margin:6px 0">Every action has its proof page. Undo puts it back and returns the question to you;
              if people undo more than ${Math.round(st.stop_rule.rate * 100)}% of the last ${st.stop_rule.window} of one kind, ChatGPT stops doing that kind.</div>
            <div class="row" style="gap:8px;margin:4px 0">${filter}</div>
            <div style="max-height:360px;overflow-y:auto">${rows || '<div class="dim" style="font-size:12.5px">Nothing yet.</div>'}</div>
          </details>
          ${pausedHtml}
        </div>`;
      const det = agentEl.querySelector("#agent-list");
      det?.addEventListener("toggle", () => { agentEl.dataset.open = det.open ? "1" : "0"; });
      agentEl.querySelector("#agent-kind")?.addEventListener("change", (e) => { agentKind = e.target.value; loadAgent(); });
      agentEl.querySelectorAll("[data-agent-undo]").forEach((btn) => btn.addEventListener("click", async () => {
        const row = btn.closest(".row");
        if (!confirmAction(`Undo what ChatGPT did?\n\n${row.innerText.replace(/\s+/g, " ").trim()}\n\nIt is put back, and the question returns to you — ChatGPT won't act on it again.`)) return;
        btn.disabled = true;
        try {
          const r = await api.undoAgentAction(btn.getAttribute("data-agent-undo"));
          toast(`Undone${r.done && r.done.length ? ": " + r.done.join(", ") : ""}`);
          await loadAgent(); await loadCounts(); await loadList(); loadResolverCard();
        } catch (err) {
          btn.disabled = false;
          toast(`Undo failed: ${err.message}`, "error");
        }
      }));
      agentEl.querySelectorAll("[data-agent-resume]").forEach((btn) => btn.addEventListener("click", async () => {
        const k = btn.getAttribute("data-agent-resume");
        if (!confirmAction(`Let ChatGPT do "${AGENT_KINDS[k] || k}" again?\n\nOnly its actions from now on count towards the stop rule.`)) return;
        try { await api.resumeAgentKind(k); toast("Turned back on"); loadAgent(); }
        catch (err) { toast(err.message, "error"); }
      }));
    }

    /* Full check (15 Dec 2026): every startup and likely duplicate on the
       company GPT — processing/full_check.py. A report first; "Apply" acts on
       that report's verdicts (they are reused, not paid for twice). */
    const fullEl = el.querySelector("#fullcheck-card");
    let fullTimer = null;

    function fullSummary(r) {
      if (!r) return "";
      if (r.refused) return `<span>Didn't run: ${esc(r.refused)}</span>`;
      const n = (k) => Number(r[k] || 0);
      const pairsSame = Object.entries(r).filter(([k]) => k.startsWith("pair:same_company")).reduce((a, [, v]) => a + v, 0);
      const bits = [`<span>${n("startups")} startups checked</span>`];
      if (r.apply) {
        bits.push(`<span>${n("moved_out")} moved to Kept out</span>`, `<span>${n("asked")} new "Is this a startup?" questions</span>`,
                  `<span>${n("duplicate_questions")} duplicate questions</span>`, `<span>${n("merged")} duplicates merged</span>`);
      } else {
        bits.push(`<span>${n("move_out")} clear non-startups</span>`, `<span>${n("ask")} doubtful names</span>`,
                  `<span>${n("flag")} to look at (old/large, wrong website)</span>`, `<span>${pairsSame} likely duplicates</span>`);
      }
      return bits.join(" · ");
    }

    async function loadFullCheck() {
      let st;
      try { st = await api.fullCheck(); } catch { fullEl.innerHTML = ""; return; }
      const last = st.last;
      const running = last && (last.status === "queued" || last.status === "running");
      let body;
      if (running) {
        const p = last.progress || {};
        body = `<div class="row" style="gap:10px;align-items:center"><span class="spinner"></span>
            <strong>Full check running…</strong>
            <span class="dim">${p.label ? `<span>${esc(p.label)}</span> · ${p.done || 0}/${p.total || "?"}` : "waiting for the worker"}</span></div>`;
      } else {
        const res = last && last.status === "done" ? last.result || {} : null;
        const canApply = res && !res.apply && !res.refused;
        const dis = !st.ready || !isAdmin;
        const why = !st.ready ? esc(st.why_not || "") : !isAdmin ? "Only a HubDrive admin can start a full check." : "";
        const lastLine = last && last.finished_at
          ? `<div class="dim" style="font-size:12px;margin-top:6px"><span>Last full check ${fmt.dateTime(last.finished_at)}</span>${res && !res.apply ? " <span>(report only)</span>" : ""}:
               ${last.status === "failed" ? `<span>failed</span> — ${esc(last.error || "")}` : fullSummary(res)}</div>` : "";
        body = `<div class="row wrap" style="gap:12px;align-items:center">
            <button class="btn" id="fullcheck-go" ${dis ? "disabled" : ""} title="${why}">Full check of all startups</button>
            ${canApply ? `<button class="btn btn--primary" id="fullcheck-apply" ${dis ? "disabled" : ""} title="${why}">Apply this report</button>` : ""}
            <span class="dim" style="font-size:12.5px;flex:1;min-width:260px">ChatGPT looks at every stored startup — is it really a startup, under its own name, with its own website? — and at every likely duplicate. First a report; nothing changes until you apply it.</span>
          </div>${lastLine}`;
      }
      fullEl.innerHTML = `<div class="card">${body}</div>`;
      fullEl.querySelector("#fullcheck-go")?.addEventListener("click", () => startFullCheck(false));
      fullEl.querySelector("#fullcheck-apply")?.addEventListener("click", () => startFullCheck(true));
      clearTimeout(fullTimer);
      if (running) fullTimer = setTimeout(loadFullCheck, 5000);
      else if (fullEl.dataset.wasRunning === "1") { loadCounts(); loadList(); loadCleanup(); }
      fullEl.dataset.wasRunning = running ? "1" : "0";
    }

    async function startFullCheck(apply) {
      const msg = apply
        ? "Apply the full check?\n\n"
          + "• Clear non-startups (hubs, programmes, events, funds, media, descriptions) go to Kept out (restorable).\n"
          + "• People's names and doubtful records become \"Is this a startup?\" questions.\n"
          + "• Likely duplicates become duplicate questions; clear ones are merged (Undo under Recent merges).\n"
          + "• Old or large companies and wrong websites are only listed — nothing changes for them.\n\n"
          + "Records you restored, confirmed, marked interesting or put in a use case are never moved."
        : "Run a full check of every startup?\n\nChatGPT reads every record (about $5–8 of this month's budget, 15–30 minutes). It only reports — nothing changes until you apply.";
      if (!confirmAction(msg)) return;
      try {
        await api.startFullCheck(apply);
        toast(apply ? "Applying the full check — you can keep working" : "Full check started — you can keep working");
      } catch (err) { toast(err.message, "error"); }
      loadFullCheck();
    }

    async function startCleanup() {
      if (!confirmAction("Clear up the Review Inbox with ChatGPT?\n\n"
          + "• Values written differently and impossible staff sizes: the stored value is kept.\n"
          + "• What the company GPT is sure of is settled; the rest stays for you with its reasoning.\n"
          + "• Duplicates are merged only when it is sure AND they share their website or a founder (Undo under Recent merges).\n"
          + "• A field is changed only from the startup's own website (shown in its History).\n"
          + "• Clear non-startups go to Kept out (restorable).\n\n"
          + "It runs in the background and takes a few minutes.")) return;
      try {
        await api.startReviewCleanup();
        toast("Clear-up started — you can keep working");
      } catch (err) { toast(err.message, "error"); }
      loadCleanup();
    }
    const countsEl = el.querySelector("#counts");
    const queueActions = el.querySelector("#queue-actions");
    const bulkToolbar = el.querySelector("#bulk-toolbar");
    const listEl = el.querySelector("#review-list");
    const detailEl = el.querySelector("#review-detail");
    const paginationEl = el.querySelector("#pagination");

    // Any filter change starts back at the first page — an offset from the
    // old filter's result set is meaningless against a new one.
    function resetAndLoad() { state.offset = 0; loadList(); renderTabs(); }

    /* Sections (7 Oct 2026): duplicates get their own place, not a filter
       option buried in a dropdown — the unclear identical-name pairs the
       Deduplicate sweep holds back land here, each saying why. */
    const tabsEl = el.querySelector("#type-tabs");
    state.typeCounts = state.typeCounts || {};
    function renderTabs() {
      const c = state.typeCounts;
      const tabs = [["", "Everything", Object.values(c).reduce((a, b) => a + b, 0)],
                    ["possible_duplicate", "🔗 Duplicates", c.possible_duplicate || 0],
                    ["field_update", "Field changes", c.field_update || 0],
                    ["anomaly", "⚠️ Anomalies", c.anomaly || 0],
                    ["legitimacy_check", "❓ Is this a startup?", c.legitimacy_check || 0]];
      tabsEl.innerHTML = tabs.map(([t, label, n]) => `
        <button class="btn btn--sm ${state.type === t ? "btn--primary" : "btn--ghost"}" data-tab="${t}">
          ${label} <span class="chip" style="margin-left:4px">${n}</span></button>`).join("");
      tabsEl.querySelectorAll("[data-tab]").forEach((b) => b.addEventListener("click", () => {
        state.type = b.dataset.tab;
        el.querySelector("#f-type").value = state.type;
        resetAndLoad();
      }));
    }

    el.querySelector("#f-status").addEventListener("change", (e) => { state.status = e.target.value; resetAndLoad(); });
    el.querySelector("#f-type").addEventListener("change", (e) => { state.type = e.target.value; resetAndLoad(); });
    el.querySelector("#f-risk").addEventListener("change", (e) => { state.risk = e.target.value; resetAndLoad(); });
    el.querySelector("#f-evidence").addEventListener("change", (e) => { state.evidenceLevel = e.target.value; resetAndLoad(); });
    el.querySelector("#f-q").addEventListener("input", debounce((e) => { state.q = e.target.value; resetAndLoad(); }, 300));

    // Re-render just the batch row (picker selection / clear button visibility)
    // without rebuilding the whole filter card.
    function mountBatchRow() {
      const row = el.querySelector("#batch-row");
      row.innerHTML = `
        <select class="select" id="f-batch-pick" style="max-width:260px" title="Jump to a bulk verify/recheck batch triggered from Browse's selection toolbar">
          <option value="">Filter by recent batch…</option>
          ${getRecentBatches().map((b) =>
            `<option value="${esc(b.run_id)}" ${state.runId === b.run_id ? "selected" : ""}>
              ${esc(b.label)} · ${b.count} startup${b.count === 1 ? "" : "s"} · ${fmt.dateTime(b.ts)}
            </option>`).join("")}
        </select>
        <input class="input mono" id="f-batch-id" placeholder="or paste a batch/run id…" style="max-width:280px;font-size:12px" value="${esc(state.runId)}">
        ${state.runId ? `<button class="btn btn--ghost btn--sm" id="f-batch-clear">✕ Clear batch filter</button>` : ""}
        ${state.runId ? `<span class="chip" style="font-size:11px">Showing only this batch</span>` : ""}`;
      row.querySelector("#f-batch-pick").addEventListener("change", (e) => { state.runId = e.target.value; mountBatchRow(); resetAndLoad(); });
      row.querySelector("#f-batch-id").addEventListener("input", debounce((e) => { state.runId = e.target.value.trim(); resetAndLoad(); }, 300));
      row.querySelector("#f-batch-clear")?.addEventListener("click", () => { state.runId = ""; mountBatchRow(); resetAndLoad(); });
    }

    // Phase 4 (autonomy plan): "what the resolver did last night" — the
    // worker's output is worthless if nobody can see it. Silent (no card at
    // all) if the resolver has never run, rather than an empty/zero card
    // implying it ran and found nothing.
    function resolverRunLine(kind, label, run) {
      if (!run) return "";
      const when = run.finished_at ? fmt.dateTime(run.finished_at) : "—";
      const bits = [`${run.judged} judged`, `${run.auto_closed} closed for you`,
                    `${run.left_pending} left pending`];
      if (kind === "research" && run.searches_used != null) bits.push(`${run.searches_used} searches`);
      if (run.unavailable) bits.push(`${run.unavailable} skipped (model unavailable)`);
      const errBit = run.error ? `<span class="dim" style="color:var(--danger,#c0392b)"> · stopped early: ${esc(run.error)}</span>` : "";
      return `<div class="row" style="gap:6px;font-size:13px">
        <strong>${label}</strong>
        <span class="dim">${when} · ${bits.join(" · ")}</span>${errBit}
      </div>`;
    }

    async function loadResolverCard() {
      try {
        const [runs, aut, mergeList] = await Promise.all([
          api.resolverLastRun(), api.autonomy().catch(() => null),
          api.recentMerges(25).catch(() => null)]);
        const merge = runs.auto_merge
          ? `<div class="row" style="gap:6px;font-size:13px"><strong>🔗 Auto-merge</strong>
               <span class="dim">${runs.auto_merge.finished_at ? fmt.dateTime(runs.auto_merge.finished_at) : "—"} ·
               ${runs.auto_merge.stats && runs.auto_merge.stats.blocked ? "blocked: " + esc(runs.auto_merge.stats.blocked) : "see Recent merges — each has Undo"}</span></div>` : "";
        const backup = runs.backup
          ? `<div class="row" style="gap:6px;font-size:13px"><strong>💾 Backup</strong>
               <span class="dim">${runs.backup.finished_at ? fmt.dateTime(runs.backup.finished_at) : "—"}${runs.backup.error ? " · FAILED: " + esc(runs.backup.error) : " · ok"}</span></div>` : "";
        // What is automated, and the evidence — never a bare "on". A field only
        // appears once a person has settled a review the model judged.
        const earned = aut ? aut.fields.filter((f) => f.earned).map((f) => f.field) : [];
        const autLine = aut
          ? `<div class="row" style="gap:6px;font-size:13px"><strong>🧭 Autonomy</strong>
               <span class="dim">${earned.length ? "auto-applying: " + earned.map(esc).join(", ")
                 : "nothing auto-applied yet — needs " + aut.min_decisions + " human decisions at ≥" + Math.round(aut.min_agreement * 100) + "% agreement per field"}
               ${aut.fields.length ? " · " + aut.fields.map((f) => esc(f.field) + " " + (f.rate == null ? "–" : Math.round(f.rate * 100) + "%") + " (" + f.n + ")").join(", ") : ""}</span></div>` : "";
        const lines = [
          resolverRunLine("resolve", "🌙 Review resolver", runs.resolve),
          resolverRunLine("research", "🔎 Research loop", runs.research),
          merge, backup, autLine,
        ].filter(Boolean);
        // Recent merges, each with its own Undo. The nightly job merges
        // without asking, so "every merge can be undone" is only true if the
        // button is somewhere a person will find it — it used to exist only as
        // a bar that appeared after a MANUAL merge. Newest first, and undo in
        // that order: a keeper that was itself merged away later can't be
        // put back until the later merge is undone.
        const merges = (mergeList && mergeList.merges) || [];
        const mergesHtml = merges.length ? `
          <details style="margin-top:6px" id="merge-list">
            <summary style="cursor:pointer;font-size:13px"><strong>↩ Recent merges</strong>
              <span class="dim">· ${merges.filter((m) => m.can_undo).length} can be undone</span></summary>
            <div class="stack" style="gap:4px;margin-top:6px;max-height:240px;overflow-y:auto">
              ${merges.map((m) => `
                <div class="row" style="gap:8px;font-size:12.5px;align-items:center">
                  <span class="dim" style="min-width:110px">${fmt.dateTime(m.created_at)}</span>
                  <span>${esc(m.loser_name)} → <strong>${esc(m.keeper_name)}</strong></span>
                  ${m.automatic ? `<span class="chip" style="font-size:10.5px">${m.via === "dedup-button" ? "dedup button" : "auto"}</span>` : ""}
                  ${m.fields_taken.length ? `<span class="dim">took ${m.fields_taken.map(esc).join(", ")}</span>` : ""}
                  <span class="grow"></span>
                  ${m.can_undo
                    ? `<button class="btn btn--ghost btn--sm" data-undo-merge="${esc(m.id)}">↩ Undo</button>`
                    : '<span class="dim">undone</span>'}
                </div>`).join("")}
            </div>
          </details>` : "";
        resolverCardEl.innerHTML = lines.length
          ? `<div class="card" style="padding:10px 16px">${lines.join("")}${mergesHtml}</div>` : "";
        resolverCardEl.querySelectorAll("[data-undo-merge]").forEach((btn) =>
          btn.addEventListener("click", async () => {
            const row = btn.closest(".row");
            if (!confirmAction(`Undo this merge?\n\n${row.innerText.replace(/\s+/g, " ").trim()}\n\nThe deleted record comes back exactly as it was.`)) return;
            btn.disabled = true;
            try {
              const r = await api.undoFieldMerge(btn.getAttribute("data-undo-merge"));
              toast(`Undone — ${r.restored} restored`);
              await loadResolverCard(); await loadCounts(); await loadList();
            } catch (err) {
              btn.disabled = false;
              toast(`Undo failed: ${err.message}`, "error");
            }
          }));
      } catch { /* non-fatal — the card is a convenience */ }
    }

    async function loadCounts() {
      try {
        // Phase Z-4: real SQL GROUP BY, not a capped client-side sample — the
        // old `limit: 500` fetch-and-tally silently under-reported the risk
        // tiles once pending passed 500, disagreeing with the Pending tile
        // (which already used the true count.count()).
        const counts = await api.reviewCounts("pending");
        const c = counts.by_risk_level || {};
        const tabsChanged = changed("reviews:tabs", counts.by_review_type || {});
        state.typeCounts = counts.by_review_type || {};
        if (tabsChanged) renderTabs();
        // Phase Y: also surface "N startups / M changes" so the grouped view's
        // count doesn't look contradictory next to the flat pending total.
        let groupsKpi = "";
        try {
          const grouped = await api.listReviewsGrouped({ status: "pending", limit: 1 });
          state.groupTotals = { total_groups: grouped.total_groups || 0, total_reviews: grouped.total_reviews || 0 };
          groupsKpi = `<div class="kpi"><div class="kpi__label">Startups w/ changes</div><div class="kpi__value">${state.groupTotals.total_groups}</div></div>`;
        } catch { /* non-fatal */ }
        if (!changed("reviews:counts", [counts, state.groupTotals])) return;
        countsEl.innerHTML = `
          <div class="kpi kpi--accent"><div class="kpi__label">Pending</div><div class="kpi__value">${counts.total ?? 0}</div></div>
          ${groupsKpi}
          <div class="kpi"><div class="kpi__label">🔴 Conflicts</div><div class="kpi__value">${c.high || 0}</div></div>
          <div class="kpi"><div class="kpi__label">🟡 New info</div><div class="kpi__value">${c.low || 0}</div></div>
          <div class="kpi"><div class="kpi__label">⚠️ Anomalies</div><div class="kpi__value">${c.anomaly || 0}</div></div>`;
      } catch { /* non-fatal — counts are a convenience */ }
    }

    async function loadList(preserveSelection = false) {
      const commonFilters = {
        status: state.status || undefined,
        risk_level: state.risk || undefined,
        evidence_level: state.evidenceLevel || undefined,
        q: state.q || undefined,
        run_id: state.runId || undefined,
      };
      // field_update entries come from the grouped endpoint (one row per
      // startup); possible_duplicate/anomaly stay flat. Fetch whichever the
      // type filter allows, in parallel. Groups are the "primary" paginated
      // list whenever they're shown (the dominant, Z-4-motivating case);
      // singles get their own offset only when narrowed to singles alone —
      // see the state.offset comment above.
      const wantGroups = !state.type || state.type === "field_update";
      const wantSingles = state.type !== "field_update";
      const groupsGetOffset = wantGroups;
      const singlesGetOffset = wantSingles && !wantGroups;

      // Possible duplicates come one row per company (every copy in it) while
      // pending; settled ones keep their per-pair history rows.
      const wantDupGroups = state.status === "pending" && (!state.type || state.type === "possible_duplicate");

      try {
        const [groupsRes, singlesRes, dupRes] = await Promise.all([
          wantGroups ? api.listReviewsGrouped({ ...commonFilters, limit: PAGE_SIZE, offset: groupsGetOffset ? state.offset : 0 }) : Promise.resolve({ groups: [] }),
          wantSingles ? api.listReviews({ ...commonFilters, review_type: (state.type && state.type !== "field_update") ? state.type : undefined, limit: PAGE_SIZE, offset: singlesGetOffset ? state.offset : 0 }) : Promise.resolve({ reviews: [] }),
          wantDupGroups ? api.listDuplicateGroups({ q: commonFilters.q, risk_level: commonFilters.risk_level, evidence_level: commonFilters.evidence_level, run_id: commonFilters.run_id, limit: 1000 }) : Promise.resolve({ groups: [] }),
        ]);
        // The 10s poll used to rebuild the list AND the open review every
        // time — the detail pane flashed a spinner, re-fetched the review and
        // lost its scroll position and any half-made choice (11 Nov 2026).
        // Same answer as last time: nothing to redraw.
        const listChanged = changed("reviews:list",
          [commonFilters, state.type, state.offset, groupsRes, singlesRes, dupRes]);
        if (preserveSelection && !listChanged) return;
        state.primaryTotal = groupsGetOffset ? (groupsRes.total_groups || 0) : (singlesRes.total || 0);
        const groupEntries = (groupsRes.groups || []).map((g) => ({
          entryId: g.master_id, kind: "group",
          master_id: g.master_id, master_name: g.master_name,
          review_ids: g.review_ids || [], review_count: g.review_count,
          risk_level: g.risk_level, first_seen: g.first_seen, last_seen: g.last_seen,
          fields: g.fields || {}, current: g.current || {}, master_missing: g.master_missing,
          created_at: g.last_seen,
        }));
        const dupEntries = (dupRes.groups || []).map((g) => ({
          entryId: `dup:${g.group_id}`, kind: "dupgroup",
          group_id: g.group_id, master_name: g.keeper_name, records: g.records || [],
          record_count: g.record_count, review_ids: g.review_ids || [], review_count: g.review_count,
          risk_level: g.risk_level, reasons: g.reasons || [], created_at: g.last_seen,
        }));
        const inDupGroup = new Set(dupEntries.flatMap((g) => g.review_ids));
        // field_update rows are represented via groups above, and grouped
        // duplicates by their company row — drop those singles so nothing
        // shows twice.
        const singleEntries = (singlesRes.reviews || [])
          .filter((r) => r.review_type !== "field_update" && !inDupGroup.has(r.id))
          .map((r) => ({ entryId: r.id, kind: "single", ...r }));
        if (wantDupGroups && state.type === "possible_duplicate") {
          state.primaryTotal = dupEntries.length + singleEntries.length;
        }

        state.reviews = [...groupEntries, ...dupEntries, ...singleEntries]
          .sort((a, b) => new Date(b.created_at || 0) - new Date(a.created_at || 0));
      } catch (err) {
        listEl.innerHTML = `<div class="empty">${esc(err.message)}</div>`;
        return;
      }

      if (!preserveSelection || !state.reviews.some((r) => r.entryId === state.selectedId)) {
        state.selectedId = state.reviews[0]?.entryId || null;
      }
      // Bulk selection: a filter change starts fresh; a background poll
      // refresh keeps it but drops any id that fell out of the loaded list
      // (resolved by someone else, or no longer matches the filter).
      if (!preserveSelection) {
        state.selectedIds.clear();
      } else {
        const loadedIds = new Set(state.reviews.map((r) => r.entryId));
        for (const id of state.selectedIds) if (!loadedIds.has(id)) state.selectedIds.delete(id);
      }
      renderList();
      // The open review is redrawn only if it is a different one now, or its
      // own data changed — never just because some other row did.
      if (!preserveSelection || detailSig() !== state.detailShownSig) renderDetail();
      renderQueueActions();
      renderPagination();
    }

    function detailSig() {
      const entry = state.reviews.find((r) => r.entryId === state.selectedId);
      return JSON.stringify([state.selectedId, entry || null]);
    }

    function renderList() {
      // Bulk-select is only meaningful for pending reviews — approve, reject
      // and delete all act on something still waiting. Every kind of row can
      // be selected (27 Oct 2026; before, grouped rows had no checkbox).
      const bulkEnabled = state.status === "pending";
      const ids = state.reviews.map((r) => r.entryId);

      if (!state.reviews.length) {
        listEl.innerHTML = `<div class="empty" style="padding:24px"><div class="empty__title">Nothing here</div>
                             <div>${state.status === "pending" ? "All clear 🎉" : "No items match these filters"}</div></div>`;
        renderBulkToolbar();
        return;
      }
      const header = bulkEnabled ? `
        <label class="row" style="padding:8px 12px;border-bottom:1px solid var(--border);gap:8px;cursor:pointer">
          <input type="checkbox" class="select-all">
          <span class="dim" style="font-size:11px">Select all ${ids.length} loaded · Shift+click selects a range · Esc clears</span>
        </label>` : "";

      listEl.innerHTML = header + state.reviews.map((entry) => {
        const risk = entry.review_type === "legitimacy_check" ? { mark: "❓" } : (RISK[entry.risk_level] || RISK.none);
        const active = entry.entryId === state.selectedId;
        const subLabel = entry.kind === "group"
          ? `Field change (grouped) · ${fmt.dateTime(entry.created_at)}`
          : entry.kind === "dupgroup"
            ? `Possible duplicate · ${entry.record_count} records, merge in one step · ${fmt.dateTime(entry.created_at)}`
            : `${TYPE_LABEL[entry.review_type]} · ${fmt.dateTime(entry.created_at)}`;
        return `
          <div class="row" data-entry-id="${esc(entry.entryId)}"
               style="padding:10px 12px;cursor:pointer;border-bottom:1px solid var(--border);gap:8px;
                      ${active ? "background:var(--brand-lime-glow);border-left:3px solid var(--accent-ink)" : "border-left:3px solid transparent"}">
            ${bulkEnabled ? `<input type="checkbox" class="row-select" data-id="${esc(entry.entryId)}" style="flex:none">` : ""}
            <span style="flex:none">${risk.mark}</span>
            <div class="grow" style="min-width:0">
              <div class="truncate" style="font-size:13px;font-weight:550">${rowLabel(entry)}</div>
              <div class="dim truncate" style="font-size:11px">${subLabel}</div>
            </div>
          </div>`;
      }).join("");

      listEl.querySelectorAll("[data-entry-id]").forEach((row) =>
        row.addEventListener("click", () => {
          // Picking a different row is an explicit "I'm done with whatever
          // was open" — release the pane so the merge screen can't strand it.
          state.detailLocked = false;
          state.selectedId = row.dataset.entryId;
          renderList();
          renderDetail();
        }));

      if (bulkEnabled) {
        wireSelection(listEl, { ids, selected: state.selectedIds, onChange: renderList });
      }
      renderBulkToolbar();
    }


    /* ── Field-level merge screen (Phase 3) ──────────────────────────────
       Side by side, one radio per field. Fields where both records already
       agree are collapsed behind a toggle: on a real pair most fields match,
       and showing thirty identical rows buries the three that need a
       decision.

       Every merge is reversible — the backend snapshots before touching
       anything — so the toast offers Undo directly rather than making
       someone hunt for it. */
    async function openMergeScreen(reviewId) {
      const host = detailEl;
      const prev = host.innerHTML;
      // Claim the pane before the first await — the poll can fire while the
      // preview request is still in flight.
      state.detailLocked = true;
      host.innerHTML = `<div class="row" style="padding:40px;justify-content:center"><span class="spinner"></span></div>`;

      let pv;
      try { pv = await api.mergePreview(reviewId); }
      catch (err) {
        state.detailLocked = false;
        host.innerHTML = `<div class="empty" style="padding:30px"><div class="empty__title">Can't merge these</div><div>${esc(err.message)}</div></div>`;
        return;
      }

      const choices = {};
      pv.fields.forEach((f) => { choices[f.field] = f.default; });
      let showSame = false;

      const fmtVal = (v) => {
        if (v === null || v === undefined || v === "") return '<span class="dim">—</span>';
        if (Array.isArray(v)) return v.length ? v.map((x) => `<span class="chip">${esc(x)}</span>`).join(" ") : '<span class="dim">—</span>';
        return esc(String(v));
      };

      function draw() {
        const differing = pv.fields.filter((f) => f.differs);
        const same = pv.fields.filter((f) => !f.differs);
        const rowsFor = (list) => list.map((f) => `
          <tr data-field="${esc(f.field)}">
            <td class="dim" style="white-space:nowrap;font-size:11px;text-transform:uppercase;letter-spacing:.05em;vertical-align:top;padding-top:11px">${esc(f.field.replace(/_/g, " "))}</td>
            <td style="vertical-align:top">
              <label class="row" style="gap:7px;align-items:flex-start;cursor:pointer">
                <input type="radio" name="m-${esc(f.field)}" value="keeper" ${choices[f.field] === "keeper" ? "checked" : ""} style="margin-top:3px;flex:none">
                <span style="font-size:12.5px;line-height:1.45">${fmtVal(f.keeper)}</span>
              </label>
            </td>
            <td style="vertical-align:top">
              <label class="row" style="gap:7px;align-items:flex-start;cursor:pointer">
                <input type="radio" name="m-${esc(f.field)}" value="incoming" ${choices[f.field] === "incoming" ? "checked" : ""} style="margin-top:3px;flex:none">
                <span style="font-size:12.5px;line-height:1.45">${fmtVal(f.incoming)}</span>
              </label>
            </td>
          </tr>`).join("");

        host.innerHTML = `
          <div class="stack" style="gap:14px">
            <div class="row" style="gap:10px;align-items:center">
              <strong style="font-size:15px">Merge field by field</strong>
              <span class="grow"></span>
              <button class="btn btn--ghost btn--sm" id="m-cancel">Cancel</button>
            </div>
            <div class="dim" style="font-size:12px">
              Pick which value survives on each row. The record on the right is deleted
              afterwards — and every merge can be undone.
            </div>
            <div class="table-wrap">
              <table class="table">
                <thead><tr>
                  <th style="width:120px">Field</th>
                  <th>Keep — <strong>${esc(pv.keeper.name)}</strong><div class="dim" style="font-weight:400;font-size:11px">survives</div></th>
                  <th>Merged away — <strong>${esc(pv.incoming.name)}</strong><div class="dim" style="font-weight:400;font-size:11px">deleted after merge</div></th>
                </tr></thead>
                <tbody>
                  ${differing.length ? rowsFor(differing) : `<tr><td colspan="3" class="dim" style="padding:14px">Nothing differs between these two.</td></tr>`}
                  ${same.length && showSame ? rowsFor(same) : ""}
                </tbody>
              </table>
            </div>
            ${same.length ? `<button class="btn btn--ghost btn--sm" id="m-toggle-same" style="align-self:flex-start">
                ${showSame ? "Hide" : "Show"} ${same.length} field${same.length === 1 ? "" : "s"} that already match
              </button>` : ""}
            <div class="row" style="gap:10px">
              <button class="btn btn--primary" id="m-go">⚖️ Merge these ${differing.length} decision${differing.length === 1 ? "" : "s"}</button>
              <span class="dim" style="font-size:11px;align-self:center">Reversible — an Undo button appears afterwards</span>
            </div>
          </div>`;

        host.querySelectorAll('input[type="radio"]').forEach((el) =>
          el.addEventListener("change", (e) => {
            const field = e.target.closest("tr").dataset.field;
            choices[field] = e.target.value;
          }));
        host.querySelector("#m-cancel")?.addEventListener("click", () => {
          state.detailLocked = false;
          host.innerHTML = prev;
          renderDetail();
        });
        host.querySelector("#m-toggle-same")?.addEventListener("click", () => { showSame = !showSame; draw(); });
        host.querySelector("#m-go")?.addEventListener("click", doMerge);
      }

      async function doMerge() {
        const btn = host.querySelector("#m-go");
        btn.disabled = true;
        btn.textContent = "Merging…";
        try {
          const res = await api.mergeReview(reviewId, choices);
          const took = res.fields_changed || [];
          toast(took.length
            ? `Merged — took ${took.length} value${took.length === 1 ? "" : "s"} from ${pv.incoming.name}`
            : `Merged — kept every value from ${pv.keeper.name}`);
          state.detailLocked = false;   // merge done — hand the pane back
          offerUndo(res.snapshot_id, pv);
          await loadCounts();
          await loadList();
        } catch (err) {
          state.detailLocked = false;
          btn.disabled = false;
          btn.textContent = "⚖️ Merge";
          toast(`Merge failed: ${err.message}`, "error");
        }
      }

      // Paint it. This call was missing: draw() was defined and then only
      // ever re-entered from its own "show matching fields" toggle, so the
      // screen stopped at the loading spinner and never rendered — the
      // preview request succeeded, nothing consumed it. Another runtime-only
      // bug `node --check` cannot see; tests/test_dashboard_smoke.py now
      // clicks this button.
      draw();
    }

    /* A persistent undo affordance, not a toast that vanishes in 4 seconds.
       Someone who merges the wrong way usually realises a moment later. */
    function offerUndo(snapshotId, pv) {
      const bar = document.createElement("div");
      bar.className = "row";
      bar.style.cssText = "gap:10px;align-items:center;padding:10px 12px;margin-bottom:12px;" +
        "border:1px solid var(--border);border-left:3px solid var(--accent-ink);" +
        "background:var(--surface-2);border-radius:var(--radius-sm)";
      bar.innerHTML = `<span style="font-size:12.5px">Merged <strong>${esc(pv.incoming.name)}</strong> into <strong>${esc(pv.keeper.name)}</strong></span>
        <span class="grow"></span>
        <button class="btn btn--sm" id="undo-now">↩ Undo</button>
        <button class="btn btn--ghost btn--sm" id="undo-dismiss">✕</button>`;
      detailEl.parentElement.insertBefore(bar, detailEl);
      bar.querySelector("#undo-dismiss").addEventListener("click", () => bar.remove());
      bar.querySelector("#undo-now").addEventListener("click", async () => {
        try {
          const r = await api.undoFieldMerge(snapshotId);
          toast(`Undone — ${esc(r.restored)} restored`);
          bar.remove();
          await loadCounts();
          await loadList();
        } catch (err) { toast(`Undo failed: ${err.message}`, "error"); }
      });
    }

    /* ── Phase Z-4: pagination past the first PAGE_SIZE rows ────────────── */
    function renderPagination() {
      const total = state.primaryTotal;
      if (total <= PAGE_SIZE) { paginationEl.innerHTML = ""; return; }
      const from = total ? state.offset + 1 : 0;
      const to = Math.min(state.offset + PAGE_SIZE, total);
      paginationEl.innerHTML = `
        <button class="btn btn--ghost btn--sm" id="page-prev" ${state.offset === 0 ? "disabled" : ""}>← Previous</button>
        <span class="dim" style="font-size:12px;align-self:center">${fmt.num(from)}–${fmt.num(to)} of ${fmt.num(total)}</span>
        <button class="btn btn--ghost btn--sm" id="page-next" ${to >= total ? "disabled" : ""}>Next →</button>`;
      paginationEl.querySelector("#page-prev")?.addEventListener("click", () => {
        state.offset = Math.max(0, state.offset - PAGE_SIZE); loadList();
      });
      paginationEl.querySelector("#page-next")?.addEventListener("click", () => {
        state.offset += PAGE_SIZE; loadList();
      });
    }

    /* ── Phase Z-4: act on EVERY review matching the current filter ─────── */
    function currentFilters() {
      return {
        status: state.status || undefined,
        review_type: state.type || undefined,
        risk_level: state.risk || undefined,
        evidence_level: state.evidenceLevel || undefined,
        q: state.q || undefined,
        run_id: state.runId || undefined,
      };
    }

    function renderQueueActions() {
      // Only meaningful for the pending queue — approve/reject and majority-
      // resolve both require status=="pending", same gate the per-row bulk
      // toolbar uses.
      if (state.status !== "pending") { queueActions.innerHTML = ""; return; }
      const wantGroups = !state.type || state.type === "field_update";
      const wantSingles = state.type !== "field_update";
      queueActions.innerHTML = `
        <div class="card row wrap" style="gap:10px;align-items:center">
          <strong style="font-size:12px" class="dim">Clear the whole queue, not just this page:</strong>
          ${wantSingles ? `
            <button class="btn btn--ghost btn--sm" id="queue-approve-all">✅ Approve all matching filter</button>
            <button class="btn btn--ghost btn--sm" id="queue-reject-all">✋ Reject all matching filter</button>` : ""}
          ${wantGroups ? `
            <button class="btn btn--ghost btn--sm" id="queue-resolve-majority">🎯 Auto-resolve by majority vote (matching filter)</button>` : ""}
        </div>`;

      queueActions.querySelector("#queue-approve-all")?.addEventListener("click", () => queueResolveFiltered("approve"));
      queueActions.querySelector("#queue-reject-all")?.addEventListener("click", () => queueResolveFiltered("reject"));
      queueActions.querySelector("#queue-resolve-majority")?.addEventListener("click", () => queueResolveGrouped());
    }

    async function queueResolveFiltered(action) {
      if (state.busy) return;
      state.busy = true;
      try {
        const dry = await api.bulkResolveFiltered(currentFilters(), action, true);
        if (!dry.matched) { toast("Nothing matches this filter"); return; }
        const verb = action === "approve" ? "Approve" : "Reject";
        const byType = Object.entries(dry.by_review_type || {}).map(([t, n]) => `${n} ${TYPE_LABEL[t] || t}`).join(", ");
        if (!confirmAction(`${verb} ALL ${dry.matched} review${dry.matched === 1 ? "" : "s"} matching the current filter (${byType})? This cannot be selectively undone — check the filter is what you mean before confirming.`)) return;

        const res = await api.bulkResolveFiltered(currentFilters(), action, false);
        const failN = (res.failed || []).length;
        toast(
          failN ? `${verb}d ${res.resolved} of ${res.total} — ${failN} failed (see console)` : `${verb}d ${res.resolved} review${res.resolved === 1 ? "" : "s"}`,
          failN ? "error" : "ok",
        );
        if (failN) console.warn(`[Reviews] bulk-resolve-filtered failures:`, res.failed);
        state.offset = 0;
        await loadCounts();
        await loadList();
      } catch (err) {
        toast(`Bulk ${action} failed: ${err.message}`, "error");
      } finally {
        state.busy = false;
      }
    }

    async function queueResolveGrouped() {
      if (state.busy) return;
      state.busy = true;
      try {
        const dry = await api.bulkResolveGrouped(currentFilters(), true);
        if (!dry.groups_matched) { toast("Nothing matches this filter"); return; }
        if (!dry.groups_resolvable) {
          toast(`All ${dry.groups_matched} matching startup${dry.groups_matched === 1 ? "" : "s"} ${dry.groups_matched === 1 ? "has" : "have"} at least one tied field — none can be auto-resolved. Pick manually per startup.`);
          return;
        }
        if (!confirmAction(
          `Auto-resolve ${dry.groups_resolvable} of ${dry.groups_matched} matching startup${dry.groups_matched === 1 ? "" : "s"} by majority vote (${dry.fields_would_apply} field${dry.fields_would_apply === 1 ? "" : "s"} total)? ` +
          `${dry.groups_skipped_tie} startup${dry.groups_skipped_tie === 1 ? "" : "s"} with a true tie on at least one field will be left pending for you to pick manually — never partially resolved.`
        )) return;

        const res = await api.bulkResolveGrouped(currentFilters(), false);
        const errN = (res.errors || []).length;
        toast(
          errN ? `Resolved ${res.groups_resolved} startups — ${errN} failed (see console)` : `Resolved ${res.groups_resolved} startup${res.groups_resolved === 1 ? "" : "s"} by majority vote`,
          errN ? "error" : "ok",
        );
        if (errN) console.warn(`[Reviews] grouped bulk-resolve failures:`, res.errors);
        state.offset = 0;
        await loadCounts();
        await loadList();
      } catch (err) {
        toast(`Majority resolve failed: ${err.message}`, "error");
      } finally {
        state.busy = false;
      }
    }

    function selectedEntries() {
      return state.reviews.filter((r) => state.selectedIds.has(r.entryId));
    }

    function renderBulkToolbar() {
      const n = state.selectedIds.size;
      if (state.status !== "pending" || !n) { bulkToolbar.innerHTML = ""; return; }
      bulkToolbar.innerHTML = `
        <div class="card row wrap" style="gap:10px;align-items:center;background:var(--surface-2)">
          <strong style="font-size:13px">${n} selected</strong>
          <button class="btn btn--primary btn--sm" id="bulk-approve-btn" title="Pairs and duplicate groups: merge. Field changes: apply each field's majority value.">✅ Approve / merge</button>
          <button class="btn btn--sm" id="bulk-reject-btn" title="Duplicates: keep them as separate companies. Field changes: discard them.">✋ Reject / keep separate</button>
          <button class="btn btn--danger btn--sm" id="bulk-delete-btn" title="Duplicates: delete the copies, keep the original. Field changes: delete the startup.">🗑 Delete selected</button>
          <span class="grow"></span>
          <button class="btn btn--ghost btn--sm" id="bulk-clear-btn">Clear selection (Esc)</button>
        </div>`;

      bulkToolbar.querySelector("#bulk-clear-btn").addEventListener("click", () => {
        state.selectedIds.clear();
        renderList();
      });
      bulkToolbar.querySelector("#bulk-approve-btn").addEventListener("click", () => bulkAct("approve"));
      bulkToolbar.querySelector("#bulk-reject-btn").addEventListener("click", () => bulkAct("reject"));
      bulkToolbar.querySelector("#bulk-delete-btn").addEventListener("click", () => bulkAct("delete"));
    }

    /* What each action does to each kind of row — said in the confirm, so
       nobody deletes a startup thinking they dismissed a suggestion. */
    const BULK_EFFECT = {
      approve: { dupgroup: "merge all copies into one record", single: "merge the pair",
                 group: "apply each field's majority value (ties stay for you)" },
      reject:  { dupgroup: "keep the copies as separate companies", single: "keep both as separate companies",
                 group: "discard the proposed changes" },
      delete:  { dupgroup: "DELETE the copies and keep the original", single: "DELETE the incoming copy",
                 group: "DELETE the startup itself" },
    };

    async function bulkAct(action) {
      if (state.busy) return;
      const entries = selectedEntries();
      if (!entries.length) return;
      const byKind = {};
      entries.forEach((e) => (byKind[e.kind] = byKind[e.kind] || []).push(e.master_name || e.incoming_name));
      const kindName = { dupgroup: "duplicate group", single: "duplicate pair", group: "startup with field changes" };
      const lines = Object.entries(byKind).map(([k, names]) =>
        `• ${names.length} ${kindName[k]}${names.length === 1 ? "" : "s"} (${nameList(names, 4)}): ${BULK_EFFECT[action][k]}`);
      const verb = { approve: "Approve", reject: "Reject", delete: "Delete" }[action];
      const undo = action === "approve" ? "\n\nEvery merge can be undone under Recent merges." : "";
      let reason = null;
      if (action === "delete") {
        reason = await askReason(`${verb} ${entries.length} selected?\n\n${lines.join("\n")}`);
        if (!reason) return;
      } else if (!confirmAction(`${verb} ${entries.length} selected?\n\n${lines.join("\n")}${undo}`)) return;

      state.busy = true;
      try {
        const payload = entries.map((e) => ({
          kind: e.kind,
          id: e.kind === "dupgroup" ? e.group_id : e.kind === "group" ? e.master_id : e.id,
          review_ids: e.review_ids || [],
        }));
        const res = await api.bulkInboxEntries(action, payload, reason);
        const failN = (res.failed || []).length;
        const skips = (res.skipped || []).map((x) => x.why).filter(Boolean);
        toast(`${verb}: ${res.done} done${failN ? ` · ${failN} failed` : ""}${skips.length ? ` · ${skips.join("; ")}` : ""}`,
              failN ? "error" : "ok");
        if (failN) console.warn(`[Reviews] bulk ${action} failures:`, res.failed);
        state.selectedIds.clear();
        state.detailLocked = false;
        await loadCounts();
        await loadList();
      } catch (err) {
        toast(`Bulk ${action} failed: ${err.message}`, "error");
      } finally {
        state.busy = false;
      }
    }

    /* ── Possible duplicates, one company: every copy a column ──────────
       27 Oct 2026, the owner's ask: not four rows for one company — one,
       with the copies side by side and a pick per field (several for a list
       like tags). Each copy's column says what happens to it: merged into
       the original, kept as a different company, or deleted. */
    async function renderDupGroupDetail(entry) {
      detailEl.dataset.showing = entry.entryId;
      detailEl.innerHTML = `<div class="row" style="padding:40px;justify-content:center"><span class="spinner"></span></div>`;
      let pv;
      try { pv = await api.duplicateGroupPreview(entry.group_id); }
      catch (err) {
        detailEl.dataset.showing = "";
        detailEl.innerHTML = `<div class="empty" style="padding:30px"><div class="empty__title">Can't show this group</div><div>${esc(err.message)}</div></div>`;
        return;
      }
      if (state.selectedId !== entry.entryId) return;      // moved on while loading

      const recs = pv.records;
      const keeper = recs.find((r) => r.keeper);
      const picks = {};
      pv.fields.forEach((f) => { picks[f.field] = new Set(f.default); });
      const mode = {};
      recs.forEach((r) => { mode[r.id] = r.keeper ? "keep" : "merge"; });
      let showSame = false;

      const isEmpty = (v) => v === null || v === undefined || v === "" || (Array.isArray(v) && !v.length);
      const fmtValue = (v) => Array.isArray(v)
        ? v.map((x) => `<span class="chip">${esc(x)}</span>`).join(" ")
        : `<span style="display:block;max-height:8em;overflow:auto">${esc(String(v))}</span>`;
      const inMerge = (id) => mode[id] === "keep" || mode[id] === "merge";

      function cell(f, r) {
        const v = f.values[r.id];
        if (isEmpty(v)) return `<td class="dim" style="vertical-align:top">—</td>`;
        const off = !inMerge(r.id);
        return `<td style="vertical-align:top;font-size:12.5px;line-height:1.45;${off ? "opacity:.35" : ""}">
          <label class="row" style="gap:7px;align-items:flex-start;cursor:${off ? "default" : "pointer"}">
            <input type="${f.list ? "checkbox" : "radio"}" name="dg-${esc(f.field)}" class="dg-pick"
                   data-field="${esc(f.field)}" data-rec="${esc(r.id)}"
                   ${picks[f.field].has(r.id) && !off ? "checked" : ""} ${off ? "disabled" : ""}
                   style="margin-top:3px;flex:none">
            ${fmtValue(v)}
          </label></td>`;
      }

      function draw() {
        const differing = pv.fields.filter((f) => f.differs);
        const same = pv.fields.filter((f) => !f.differs);
        const nMerge = recs.filter((r) => mode[r.id] === "merge").length;
        const nSep = recs.filter((r) => mode[r.id] === "separate").length;
        const nDel = recs.filter((r) => mode[r.id] === "delete").length;
        const rowsFor = (list) => list.map((f) => `
          <tr>
            <td class="dim" style="white-space:nowrap;font-size:11px;text-transform:uppercase;letter-spacing:.05em;vertical-align:top;padding-top:11px">
              ${esc(f.field.replace(/_/g, " "))}${f.list ? `<div style="text-transform:none;letter-spacing:0">pick any</div>` : ""}</td>
            ${recs.map((r) => cell(f, r)).join("")}
          </tr>`).join("");

        detailEl.innerHTML = `
          <div class="stack" style="gap:14px">
            <div class="row wrap" style="gap:10px;align-items:center">
              <span>${(RISK[entry.risk_level] || RISK.none).mark}</span>
              <strong style="font-size:15px">${esc(keeper.name)} — ${recs.length} records</strong>
              <span class="chip">Possible duplicate</span>
            </div>
            <div class="dim" style="font-size:12px">
              One column per record. Pick the value to keep on each row; for a list (tags) tick as many as you like.
              Under each copy, choose whether it is merged in, a different company, or deleted.
            </div>
            <div class="table-wrap" style="overflow-x:auto">
              <table class="table" id="dg-table">
                <thead><tr>
                  <th style="width:110px">Field</th>
                  ${recs.map((r) => `
                    <th style="min-width:210px;vertical-align:top;font-weight:400;text-transform:none;letter-spacing:0">
                      <div class="row wrap" style="gap:6px;align-items:center">
                        <strong style="font-size:13px">${esc(r.name)}</strong>
                        ${r.keeper ? `<span class="chip chip--brand" style="font-size:10.5px">original · kept</span>` : ""}
                      </div>
                      <div class="dim" style="font-size:11px">added ${fmt.dateTime(r.created_at)}${r.source_url ? ` · <a href="${esc(r.source_url)}" target="_blank" rel="noopener noreferrer">source ↗</a>` : ""}</div>
                      ${r.why_flagged ? `<div class="dim" style="font-size:11px;margin-top:3px">${esc(r.why_flagged)}</div>` : ""}
                      ${r.keeper ? "" : `
                        <select class="select dg-mode" data-rec="${esc(r.id)}" style="margin-top:6px;font-size:12px;padding:4px 6px">
                          <option value="merge" ${mode[r.id] === "merge" ? "selected" : ""}>Merge into original</option>
                          <option value="separate" ${mode[r.id] === "separate" ? "selected" : ""}>Different company — keep</option>
                          <option value="delete" ${mode[r.id] === "delete" ? "selected" : ""}>Delete this copy</option>
                        </select>`}
                    </th>`).join("")}
                </tr></thead>
                <tbody>
                  ${differing.length ? rowsFor(differing) : `<tr><td colspan="${recs.length + 1}" class="dim" style="padding:14px">Every field matches across these records.</td></tr>`}
                  ${same.length && showSame ? rowsFor(same) : ""}
                </tbody>
              </table>
            </div>
            ${same.length ? `<button class="btn btn--ghost btn--sm" id="dg-toggle-same" style="align-self:flex-start">
                ${showSame ? "Hide" : "Show"} ${same.length} field${same.length === 1 ? "" : "s"} that already match</button>` : ""}
            <div class="row wrap" style="gap:10px;align-items:center">
              <button class="btn btn--primary" id="dg-go">⚖️ Save: ${[
                nMerge && `merge ${nMerge}`, nSep && `keep ${nSep} separate`, nDel && `delete ${nDel}`,
              ].filter(Boolean).join(", ") || "nothing to do"}</button>
              <button class="btn btn--sm" id="dg-all-separate">Keep all separate</button>
              <button class="btn btn--danger btn--sm" id="dg-all-delete">Delete all copies</button>
              <span class="dim" style="font-size:11px">Merges can be undone under Recent merges</span>
            </div>
          </div>`;

        detailEl.querySelectorAll(".dg-pick").forEach((el) => el.addEventListener("change", (e) => {
          state.detailLocked = true;
          const { field, rec } = e.target.dataset;
          const f = pv.fields.find((x) => x.field === field);
          if (f.list) {
            if (e.target.checked) picks[field].add(rec); else picks[field].delete(rec);
          } else {
            picks[field] = new Set([rec]);
          }
        }));
        detailEl.querySelectorAll(".dg-mode").forEach((el) => el.addEventListener("change", (e) => {
          state.detailLocked = true;
          mode[e.target.dataset.rec] = e.target.value;
          draw();
        }));
        detailEl.querySelector("#dg-toggle-same")?.addEventListener("click", () => { showSame = !showSame; draw(); });
        detailEl.querySelector("#dg-go").addEventListener("click", () => save());
        detailEl.querySelector("#dg-all-separate").addEventListener("click", () => {
          if (!confirmAction(`Keep all ${recs.length} records of ${keeper.name} as separate companies?`)) return;
          recs.forEach((r) => { if (!r.keeper) mode[r.id] = "separate"; });
          save(true);
        });
        detailEl.querySelector("#dg-all-delete").addEventListener("click", async () => {
          const reason = await askReason(`Delete the ${recs.length - 1} cop${recs.length === 2 ? "y" : "ies"} of ${keeper.name} and keep only the original?`,
            { suggestions: ["Duplicate", "Wrong or outdated data"] });
          if (!reason) return;
          recs.forEach((r) => { if (!r.keeper) mode[r.id] = "delete"; });
          save(reason);
        });
      }

      async function save(givenReason = null) {
        const ofMode = (m) => recs.filter((r) => mode[r.id] === m).map((r) => r.id);
        const del = ofMode("delete");
        let reason = typeof givenReason === "string" ? givenReason : null;
        if (del.length && !reason) {
          reason = await askReason(`Delete ${del.length} cop${del.length === 1 ? "y" : "ies"}?`,
            { suggestions: ["Duplicate", "Wrong or outdated data"] });
          if (!reason) return;
        }
        const btn = detailEl.querySelector("#dg-go");
        if (btn) { btn.disabled = true; btn.textContent = "Saving…"; }
        try {
          const res = await api.mergeDuplicateGroup(entry.group_id, {
            picks: Object.fromEntries(Object.entries(picks).map(([f, set]) => [f, [...set]])),
            separate: ofMode("separate"), delete: del,
          }, reason);
          toast([res.merged && `Merged ${res.merged} into ${keeper.name}`,
                 res.separate && `${res.separate} kept separate`,
                 res.deleted && `${res.deleted} deleted`].filter(Boolean).join(" · ") || "Nothing changed");
          state.detailLocked = false;
          detailEl.dataset.showing = "";
          await loadCounts();
          await loadList();
        } catch (err) {
          state.detailLocked = false;
          toast(`Couldn't save: ${err.message}`, "error");
          draw();
        }
      }

      draw();
    }

    /* ── Phase Y: grouped detail — one section per field, all candidates ── */
    function renderGroupDetail(entry) {
      const risk = RISK[entry.risk_level] || RISK.none;
      const fieldNames = Object.keys(entry.fields);

      detailEl.innerHTML = `
        <div class="stack" style="gap:16px">
          <div class="row">
            <span style="font-size:18px">${risk.mark}</span>
            <span class="card__title" style="font-size:15px">${esc(entry.master_name)}</span>
            <span class="chip ${risk.chip}">${risk.label}</span>
            <span class="dim" style="margin-left:auto;font-size:12px">${entry.review_count} pending change${entry.review_count === 1 ? "" : "s"} · first seen ${fmt.dateTime(entry.first_seen)}</span>
          </div>

          ${entry.master_missing ? `<div class="card" style="background:var(--surface-2)"><span class="chip chip--danger">Record no longer exists</span></div>` : ""}

          <div class="dim" style="font-size:12px">Decide each field on its own — Apply or Reject settles just that field and leaves the rest pending. Or pick across all of them and use "Apply all selections" at the bottom.</div>

          <div class="stack" style="gap:14px">
            ${fieldNames.map((field) => {
              const candidates = entry.fields[field] || [];
              const current = entry.current ? entry.current[field] : undefined;
              return `
                <div class="card" style="background:var(--surface-2)" data-field-card="${esc(field)}">
                  <div class="row" style="margin-bottom:6px">
                    <div class="dim" style="font-size:11px;text-transform:uppercase;letter-spacing:.06em">${esc(field)}</div>
                    <button class="btn btn--ghost btn--sm" data-history-toggle="${esc(field)}"
                            style="margin-left:auto;font-size:11px;padding:2px 8px">history ▾</button>
                  </div>
                  <div style="font-size:12px;margin-bottom:8px"><span class="dim">Current:</span> ${esc(String(current ?? ""), "—")}</div>
                  <div data-history-panel="${esc(field)}" style="display:none;margin-bottom:8px"></div>
                  <div class="stack" style="gap:6px">
                    ${candidates.map((c, i) => `
                      <label class="row" style="gap:8px;align-items:flex-start;font-size:13px">
                        <input type="radio" name="field-${esc(field)}" value="${i}" ${i === 0 ? "checked" : ""} style="margin-top:3px">
                        <span>${esc(String(c.value), "—")}
                          <span class="dim" style="font-size:11px">
                            ${c.count > 1 ? `× ${c.count} · ` : ""}${esc(c.sources?.[0]?.source, "unknown source")} · ${fmt.dateTime(c.sources?.[0]?.at)}
                          </span>
                        </span>
                      </label>`).join("")}
                    <label class="row" style="gap:8px;font-size:13px">
                      <input type="radio" name="field-${esc(field)}" value="__reject__">
                      <span class="dim">Reject — keep current value</span>
                    </label>
                  </div>
                  <div class="row" style="gap:8px;margin-top:10px">
                    <button class="btn btn--sm" data-apply-field="${esc(field)}">Apply this field</button>
                    <button class="btn btn--ghost btn--sm" data-reject-field="${esc(field)}">Reject</button>
                    <span class="dim" style="font-size:11px;align-self:center">settles only ${esc(field)}</span>
                  </div>
                </div>`;
            }).join("")}
          </div>

          <div class="row wrap" style="gap:10px">
            <button class="btn btn--primary" id="apply-group-btn">✅ Apply all selections</button>
            <span class="dim" style="font-size:12px;align-self:center">Applies every pick above at once and closes all ${entry.review_count} pending change${entry.review_count === 1 ? "" : "s"} for this startup.</span>
            ${entry.master_missing ? "" : `<button class="btn btn--ghost btn--danger" id="not-startup-btn" style="margin-left:auto"
                title="Delete this record and its pending changes, and never ingest it again">🚫 Not a startup — delete</button>`}
          </div>
        </div>`;

      detailEl.querySelector("#apply-group-btn").addEventListener("click", () => applyGroupSelections(entry));

      // Touching a picker is unsaved intent. The 10s poll repaints this pane,
      // which would reset every radio back to its default and throw away
      // picks made across several fields — the same clobber the merge screen
      // hit, just less obvious because the pane looks unchanged afterwards.
      // Cleared once a decision completes, or when another row is selected.
      detailEl.querySelectorAll('input[type="radio"][name^="field-"]').forEach((el) =>
        el.addEventListener("change", () => { state.detailLocked = true; }));

      detailEl.querySelectorAll("[data-apply-field]").forEach((btn) =>
        btn.addEventListener("click", () => {
          const field = btn.getAttribute("data-apply-field");
          const checked = detailEl.querySelector(`input[name="field-${CSS.escape(field)}"]:checked`);
          if (!checked || checked.value === "__reject__") {
            // "Apply" with Reject selected is ambiguous — say so rather than
            // silently doing one of the two.
            toast(`Pick a value for "${field}" first, or use Reject.`, "error");
            return;
          }
          const cand = entry.fields[field][parseInt(checked.value, 10)];
          resolveOneField(entry, field, { value: cand.value });
        }));

      detailEl.querySelectorAll("[data-reject-field]").forEach((btn) =>
        btn.addEventListener("click", () => {
          const field = btn.getAttribute("data-reject-field");
          resolveOneField(entry, field, { reject: true });
        }));

      detailEl.querySelectorAll("[data-history-toggle]").forEach((btn) =>
        btn.addEventListener("click", () => toggleFieldHistory(entry, btn)));
      detailEl.querySelector("#not-startup-btn")?.addEventListener("click", () => notAStartup(entry));
    }

    /* "This is not a startup": delete it, its pending changes, and put it on
       the block list so the next crawl doesn't bring it back (DZ.S, 14 Oct
       2026 — deleted and re-inserted again and again). */
    async function notAStartup(entry) {
      if (state.busy) return;
      const reason = await askReason(
        `Delete "${entry.master_name}" and never add it again?\n\n` +
        `It is removed together with its ${entry.review_count} pending change${entry.review_count === 1 ? "" : "s"}, ` +
        `and its name and website are put on a block list so the crawler skips it from now on. ` +
        `Restoring it from the Trash lifts the block.`,
        { suggestions: ["Not a startup", "An investor or fund", "An event or programme", "A person, not a company", "A city or a topic"] });
      if (!reason) return;
      state.busy = true;
      try {
        await api.deleteGroupedStartup(entry.master_id, true, reason);
        toast(`"${entry.master_name}" deleted and blocked`);
        state.selectedId = null;
        await loadCounts();
        await loadList();
        loadBlocked();
      } catch (err) {
        toast(`Delete failed: ${err.message}`, "error");
      } finally {
        state.busy = false;
      }
    }

    /* The block list: what was deleted as "not a startup", with a way back. */
    async function loadBlocked() {
      const box = el.querySelector("#blocked-box");
      if (!box) return;
      let res;
      try { res = await api.listExcluded(); } catch { return; }
      const rows = res.excluded || [];
      if (!rows.length) { box.innerHTML = ""; return; }
      const wasOpen = box.querySelector("details")?.open;
      box.innerHTML = `
        <details ${wasOpen ? "open" : ""} style="border:1px solid var(--border);border-radius:8px;padding:8px 12px">
          <summary style="cursor:pointer;font-size:13px">🚫 Blocked — not startups
            <span class="chip" style="margin-left:6px">${rows.length}</span>
            <span class="dim" style="font-size:12px"> · never ingested again</span></summary>
          <div class="stack" style="gap:4px;margin-top:8px">
            ${rows.map((r) => `<div class="row" style="gap:10px;font-size:13px">
              <strong>${esc(r.name)}</strong>
              <span class="dim">${esc(r.domain || "no website")} · ${fmt.dateTime(r.created_at)}</span>
              <button class="btn btn--ghost btn--sm" style="margin-left:auto" data-allow="${esc(r.id)}" data-allow-name="${esc(r.name)}">Allow again</button>
            </div>`).join("")}
          </div>
        </details>`;
      box.querySelectorAll("[data-allow]").forEach((b) => b.addEventListener("click", async () => {
        const reason = await askReason(`Allow "${b.dataset.allowName}" again? It comes off the block list and can be added by the next crawl.`,
          { title: "Allow again — why?", action: "Allow again", suggestions: ["It is a startup after all", "Blocked by mistake"] });
        if (!reason) return;
        try {
          await api.allowExcluded(b.dataset.allow, reason);
          toast(`"${b.dataset.allowName}" can be ingested again`);
          loadBlocked();
        } catch (err) { toast(err.message, "error"); }
      }));
    }


    /* ── "Is this a startup?" (27 Oct 2026, processing/legitimacy.py) ─────
       A new name the check was unsure about, which the overnight second
       opinion and a free web search could not settle either. Keep it,
       give it its real name (when the text named a founder or a
       description instead), or send it to "Kept out" — restorable. */
    function renderLegitimacyDetail(rv, entry) {
      const ev = rv.evidence || {};
      const m = rv.master || {};
      const doubts = ((ev.legitimacy || {}).reasons || []).filter((r) => r.weight < 0);
      const judge = ev.judge || null;
      const web = ev.web || null;
      const suggested = ev.suggested_name || "";
      const isPending = rv.status === "pending";
      detailEl.innerHTML = `
        <div class="stack" style="gap:16px">
          <div class="row">
            <span style="font-size:18px">❓</span>
            <span class="card__title" style="font-size:15px">Is “${esc(m.name || rv.master_name)}” a startup?</span>
            <span class="dim" style="margin-left:auto;font-size:12px">via ${esc(rv.source, "unknown source")}</span>
          </div>
          <div class="card">
            <div style="font-size:13px;line-height:1.5">${esc(m.one_liner || m.description || "No description")}</div>
            <div class="dim" style="font-size:12px;margin-top:6px">${[m.city, m.country, m.website].filter(Boolean).map((x) => esc(x)).join(" · ") || "No location or website"}</div>
          </div>
          <div class="card" style="border-color:var(--warning)">
            <div class="dim" style="font-size:11px;text-transform:uppercase;letter-spacing:.06em;margin-bottom:6px">Why it was held</div>
            <div class="row wrap" style="gap:6px">${doubts.map((r) => `<span class="chip chip--warning" style="font-size:11px">${esc(r.detail)}</span>`).join("") || '<span class="dim">—</span>'}</div>
            ${judge ? `<div style="font-size:13px;margin-top:10px"><strong>Second opinion:</strong> ${esc((judge.entity_type || "").replace(/_/g, " "))}
              <span class="dim">(${esc(judge.confidence)})</span> — ${esc(judge.reason || "")}</div>` : ""}
          </div>
          ${web && web.results && web.results.length ? `
            <div class="card">
              <div class="dim" style="font-size:11px;text-transform:uppercase;letter-spacing:.06em;margin-bottom:6px">Free web search · ${esc(web.query)}</div>
              <div class="stack" style="gap:6px">${web.results.map((r) => `
                <div style="font-size:12px"><a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.title || r.url)}</a>
                  <div class="dim">${esc(r.snippet || "")}</div></div>`).join("")}</div>
            </div>` : ""}
          ${rv.master_excerpt ? `
            <details class="card"><summary style="cursor:pointer;font-size:13px">Source text</summary>
              <div style="font-size:12px;line-height:1.5;white-space:pre-wrap;margin-top:8px">${esc(rv.master_excerpt)}</div></details>` : ""}
          ${isPending ? `
            <div class="stack" style="gap:10px">
              <div class="row wrap" style="gap:10px">
                <button class="btn btn--primary" id="keep-btn">✅ Keep — it's a startup</button>
                <button class="btn btn--danger" id="out-btn" title="Removed from your startups and listed under 'Kept out' — you can restore it">🚫 Not a startup</button>
              </div>
              <div class="row wrap" style="gap:8px">
                <input class="input" id="rename-input" placeholder="The company's real name…" value="${esc(suggested)}" style="max-width:260px">
                <button class="btn" id="rename-btn">✏️ Rename and keep</button>
                ${suggested ? `<span class="dim" style="font-size:12px">Suggested from the source text</span>` : ""}
              </div>
            </div>` : `<span class="chip">Already ${esc(rv.status)}</span>`}
        </div>`;
      detailEl.querySelector("#keep-btn")?.addEventListener("click", () => act("approve", entry.id));
      detailEl.querySelector("#out-btn")?.addEventListener("click", () => act("reject", entry.id));
      detailEl.querySelector("#rename-btn")?.addEventListener("click", async () => {
        const name = detailEl.querySelector("#rename-input").value.trim();
        if (!name) { toast("Type the company's name first", "error"); return; }
        if (state.busy) return;
        state.busy = true;
        try {
          await api.renameAndKeep(entry.id, name);
          toast(`Renamed to “${name}” and kept`);
          await loadCounts();
          await loadList();
        } catch (err) { toast(`Rename failed: ${err.message}`, "error"); }
        finally { state.busy = false; }
      });
    }

    /* Names the check kept out of the startups table: why, and a way back. */
    const rejected = { items: [], total: 0, q: "", selected: new Set() };
    async function loadRejected() {
      const box = el.querySelector("#rejected-box");
      if (!box) return;
      let res;
      try { res = await api.listRejectedCandidates({ q: rejected.q || undefined, limit: 200 }); } catch { return; }
      rejected.items = res.items || [];
      rejected.total = res.total || 0;
      if (!rejected.total && !rejected.q) { box.innerHTML = ""; return; }
      renderRejected();
    }
    function renderRejected() {
      const box = el.querySelector("#rejected-box");
      const wasOpen = box.querySelector("details")?.open;
      const ids = rejected.items.map((r) => r.id);
      const n = ids.filter((i) => rejected.selected.has(i)).length;
      box.innerHTML = `
        <details ${wasOpen ? "open" : ""} style="border:1px solid var(--border);border-radius:8px;padding:8px 12px">
          <summary style="cursor:pointer;font-size:13px">🧹 Kept out — not startups
            <span class="chip" style="margin-left:6px">${rejected.total}</span>
            <span class="dim" style="font-size:12px"> · labels, people, events, funds and old firms the check turned away. Restore any mistake.</span></summary>
          <div class="row wrap" style="gap:8px;margin:8px 0">
            <input class="input" id="rej-q" placeholder="Filter…" style="max-width:200px" value="${esc(rejected.q)}">
            <label class="row" style="gap:6px;font-size:12px"><input type="checkbox" class="select-all"> Select all ${ids.length}</label>
            <button class="btn btn--sm" id="rej-restore" ${n ? "" : "disabled"}>↩️ Restore ${n || ""}</button>
            <button class="btn btn--ghost btn--sm" id="rej-delete" ${n ? "" : "disabled"}>Forget ${n || ""}</button>
          </div>
          <div class="stack" style="gap:2px;max-height:50vh;overflow-y:auto">
            ${rejected.items.map((r) => `
              <div style="border-top:1px solid var(--border);padding:6px 0">
                <div class="row" style="gap:8px;font-size:13px">
                  <input type="checkbox" class="row-select" data-id="${esc(r.id)}">
                  <strong>${esc(r.name)}</strong>
                  <span class="chip" style="font-size:11px">${esc((r.kind || "").replace(/_/g, " "))}</span>
                  <span class="dim" style="font-size:12px">${esc(r.source || "")} · ${fmt.dateTime(r.last_seen)}${r.seen_count > 1 ? ` · seen ${r.seen_count}×` : ""}</span>
                  <button class="btn btn--ghost btn--sm" style="margin-left:auto" data-restore="${esc(r.id)}">Restore</button>
                </div>
                <div class="row wrap" style="gap:4px;margin:4px 0 0 24px">
                  ${(r.reasons || []).map((x) => `<span class="chip chip--warning" style="font-size:11px">${esc(x.detail)}</span>`).join("")}
                </div>
                ${r.description ? `<div class="dim" style="font-size:12px;margin-left:24px">${esc(r.description)}</div>` : ""}
              </div>`).join("")}
          </div>
        </details>`;
      wireSelection(box, { ids, selected: rejected.selected, onChange: renderRejected });
      box.querySelector("#rej-q").addEventListener("input", debounce((e) => { rejected.q = e.target.value; loadRejected(); }, 300));
      const run = async (action, list, reason) => {
        try {
          const res = await api.rejectedCandidatesBulk(action, list, reason);
          list.forEach((i) => rejected.selected.delete(i));
          const ok = (res.done || []).length, bad = (res.failed || []).length;
          toast(`${action === "restore" ? "Restored" : "Forgotten"}: ${ok}${bad ? ` · ${bad} failed (${esc(res.failed[0].error)})` : ""}`, bad ? "error" : undefined);
          loadRejected();
          if (action === "restore") { loadCounts(); loadList(); }
        } catch (err) { toast(err.message, "error"); }
      };
      box.querySelectorAll("[data-restore]").forEach((b) => b.addEventListener("click", () => run("restore", [b.dataset.restore])));
      box.querySelector("#rej-restore").addEventListener("click", () => run("restore", [...rejected.selected]));
      box.querySelector("#rej-delete").addEventListener("click", async () => {
        const reason = await askReason(`Forget ${rejected.selected.size} name(s)? They disappear from this list; a later sighting is judged again.`,
          { title: "Forget — why?", action: "Forget", suggestions: ["Checked, not startups", "Clearing the list"] });
        if (reason) run("delete", [...rejected.selected], reason);
      });
    }

    /* ── Per-field history, loaded on demand ─────────────────────────────── */
    async function toggleFieldHistory(entry, btn) {
      const field = btn.getAttribute("data-history-toggle");
      const panel = detailEl.querySelector(`[data-history-panel="${CSS.escape(field)}"]`);
      if (!panel) return;
      if (panel.style.display !== "none") {
        panel.style.display = "none";
        btn.textContent = "history ▾";
        return;
      }
      panel.style.display = "";
      btn.textContent = "history ▴";
      if (panel.dataset.loaded) return;       // fetch once per open detail
      panel.innerHTML = `<span class="dim" style="font-size:11px">loading…</span>`;
      try {
        const res = await api.fieldHistory(entry.master_id, field);
        const rows = res.history || [];
        panel.dataset.loaded = "1";
        panel.innerHTML = rows.length
          ? `<div class="stack" style="gap:3px;font-size:11px;border-left:2px solid var(--border);padding-left:8px">
               ${rows.map((h) => `
                 <div class="row" style="gap:6px">
                   <span class="dim" style="min-width:104px">${fmt.dateTime(h.changed_at)}</span>
                   <span class="chip" style="font-size:10px">${esc(h.source, "system")}</span>
                   <span>${esc(String(h.old ?? ""), "—")} → <strong>${esc(String(h.new ?? ""), "—")}</strong></span>
                 </div>`).join("")}
             </div>`
          : `<span class="dim" style="font-size:11px">No recorded changes for this field yet. The change log only covers edits made since it shipped — there is no backfill.</span>`;
      } catch (err) {
        panel.innerHTML = `<span class="dim" style="font-size:11px">Couldn't load history: ${esc(err.message)}</span>`;
      }
    }

    async function resolveOneField(entry, field, { value = null, reject = false }) {
      if (state.busy) return;
      const what = reject
        ? `Reject every proposed value for "${field}" and keep the current one?`
        : `Apply "${String(value)}" to ${field}?`;
      if (!confirmAction(`${what}\n\nThis settles only ${field}. Any other pending fields for "${entry.master_name}" stay in the queue.`)) return;

      state.busy = true;
      try {
        const res = await api.resolveSingleField(entry.master_id, field, { value, reject });
        const closed = res.approved_review_ids.length + res.rejected_review_ids.length;
        toast(
          `${res.applied ? `Applied ${field}` : `Rejected ${field}`}` +
          (closed ? ` · closed ${closed} review${closed === 1 ? "" : "s"}` : "") +
          (res.still_pending_review_ids.length
            ? ` · ${res.still_pending_review_ids.length} review${res.still_pending_review_ids.length === 1 ? "" : "s"} still have other fields`
            : "")
        );
        // A deliberate action: hand the pane back so it repaints with this
        // field settled. Other unsubmitted picks reset on that repaint — a
        // visible result of the user's own click, unlike the silent poll wipe.
        state.detailLocked = false;
        await loadCounts();
        await loadList(true);
      } catch (err) {
        toast(`Could not settle ${field}: ${err.message}`, "error");
      } finally {
        state.busy = false;
      }
    }

    async function applyGroupSelections(entry) {
      if (state.busy) return;
      const selections = {};
      for (const field of Object.keys(entry.fields)) {
        const checked = detailEl.querySelector(`input[name="field-${CSS.escape(field)}"]:checked`);
        if (checked && checked.value !== "__reject__") {
          const idx = parseInt(checked.value, 10);
          selections[field] = entry.fields[field][idx].value;
        }
      }
      if (!confirmAction(`Apply the selected values to "${entry.master_name}" and close all ${entry.review_count} pending change${entry.review_count === 1 ? "" : "s"}? Unselected candidates are rejected and won't be re-proposed.`)) return;

      state.busy = true;
      try {
        const res = await api.resolveGroupedReviews(entry.master_id, selections);
        toast(`Applied ${res.applied_fields.length} field${res.applied_fields.length === 1 ? "" : "s"} · closed ${res.approved_review_ids.length + res.rejected_review_ids.length} review${(res.approved_review_ids.length + res.rejected_review_ids.length) === 1 ? "" : "s"}`);
        state.detailLocked = false;
        await loadCounts();
        await loadList();
      } catch (err) {
        toast(`Apply failed: ${err.message}`, "error");
      } finally {
        state.busy = false;
      }
    }

    async function renderDetail() {
      // The detail pane is repainted by the 10s background poll. When the
      // user has opened a sub-screen in it (the field-by-field merge table,
      // mid-decision), that repaint silently destroyed their work-in-progress
      // — reported as "I click merge field by field, it processes, and
      // nothing happens": the screen DID render, then the next poll tick
      // wiped it. Anything that takes over the pane sets state.detailLocked
      // and is responsible for clearing it again.
      if (state.detailLocked) return;
      state.detailShownSig = detailSig();
      if (!state.selectedId) {
        detailEl.innerHTML = `<div class="empty" style="padding:40px">Select an item from the list</div>`;
        return;
      }
      const entry = state.reviews.find((r) => r.entryId === state.selectedId);
      if (!entry) {
        detailEl.innerHTML = `<div class="empty" style="padding:40px">Select an item from the list</div>`;
        return;
      }
      if (entry.kind === "dupgroup") {
        // The poll repaints every 10s; re-fetching the preview each time
        // would flicker. Repaint only when it is a different group.
        if (detailEl.dataset.showing === entry.entryId) return;
        renderDupGroupDetail(entry);
        return;
      }
      detailEl.dataset.showing = "";
      if (entry.kind === "group") {
        renderGroupDetail(entry);
        return;
      }

      detailEl.innerHTML = `<div class="row" style="padding:40px;justify-content:center"><span class="spinner"></span></div>`;

      let rv;
      try { rv = await api.getReview(entry.id); }
      catch (err) { detailEl.innerHTML = `<div class="empty">${esc(err.message)}</div>`; return; }

      if (rv.review_type === "legitimacy_check") { renderLegitimacyDetail(rv, entry); return; }
      const risk = RISK[rv.risk_level] || RISK.none;
      const isPending = rv.status === "pending";

      const m = rv.master || {}, inc = rv.incoming || {};
      const bodyHtml = `
        <div class="grid-2">
          <div>
            <div class="row" style="margin-bottom:6px">
              <div class="dim" style="font-size:11px;text-transform:uppercase;letter-spacing:.06em">Existing record</div>
              ${isPending ? `<button class="btn btn--ghost btn--sm" style="margin-left:auto;font-size:11px" id="delete-master-btn" title="Neither merge nor keep — permanently remove this record">🗑 Delete</button>` : ""}
            </div>
            <div class="stack" style="gap:4px;font-size:13px">
              ${PROFILE_FIELDS.map((f) => `<div><span class="dim">${f}:</span> ${esc(m[f], "—")}</div>`).join("")}
            </div>
          </div>
          <div>
            <div class="row" style="margin-bottom:6px">
              <div class="dim" style="font-size:11px;text-transform:uppercase;letter-spacing:.06em">Incoming record</div>
              ${isPending ? `<button class="btn btn--ghost btn--sm" style="margin-left:auto;font-size:11px" id="delete-incoming-btn" title="Neither merge nor keep — permanently remove this record">🗑 Delete</button>` : ""}
            </div>
            <div class="stack" style="gap:4px;font-size:13px">
              ${PROFILE_FIELDS.map((f) => `<div><span class="dim">${f}:</span> ${esc(inc[f], "—")}</div>`).join("")}
            </div>
          </div>
        </div>`;

      // Two unrelated evidence shapes share this field: the duplicate-matcher
      // produces {signal_name: 0.0-1.0, ...} (rendered as % bars below), but
      // web-verification evidence is {web_verdict: {...}, search_results:
      // [...]} — dicts/arrays, not scores. Treating them as numbers silently
      // produced "NaN%" bars and hid exactly the source citations a reviewer
      // needs (found live 29 Jul, reviewing a Boston/Greece location
      // conflict). Detect the shape and render each appropriately.
      const rawEvidence = rv.evidence || {};
      const isWebVerification = "web_verdict" in rawEvidence || "search_results" in rawEvidence;

      let evidenceRows;
      if (isWebVerification) {
        const sources = rawEvidence.search_results || [];
        evidenceRows = `
          <div class="dim" style="font-size:11px;text-transform:uppercase;letter-spacing:.06em;margin-bottom:6px">Sources checked (live web search)</div>
          <div class="stack" style="gap:4px">
            ${sources.length ? sources.map((s) => `
              <div style="font-size:12px">
                <a href="${esc(s.url)}" target="_blank" rel="noopener">${esc(s.title || s.url)}</a>
              </div>`).join("") : '<div class="dim" style="font-size:12px">No search results recorded</div>'}
          </div>`;
      } else {
        // Only the numeric match signals are percentage bars. evidence carries
        // non-numeric entries too — `evidence_level` is the string "minimal"/
        // "normal", and the resolver writes structured verdict objects
        // (adjudication / field_adjudications / resolved_fields) — and
        // multiplying those by 100 rendered a literal "NaN%" bar, reported
        // from the dashboard. Numbers get a bar, the evidence level gets a
        // chip, and the verdict objects are skipped: their content is already
        // shown in the AI-explanation banner below, in prose.
        const entries = Object.entries(rawEvidence).filter(([k]) => k !== "aggregate_score");
        const numeric = entries.filter(([, v]) => typeof v === "number" && isFinite(v));
        const level = rawEvidence.evidence_level;

        evidenceRows = numeric.map(([k, v]) => `
            <div>
              <div class="row" style="font-size:12px"><span class="dim">${esc(k.replace(/_/g, " "))}</span>
                <span class="mono" style="margin-left:auto">${(v * 100).toFixed(0)}%</span></div>
              <div style="background:var(--surface-2);border-radius:4px;height:6px;overflow:hidden;margin-top:3px">
                <span style="display:block;height:100%;width:${Math.max(0, Math.min(100, v * 100))}%;background:var(--meter)"></span>
              </div>
            </div>`).join("");

        if (level) {
          evidenceRows += `
            <div class="row" style="font-size:12px;margin-top:2px">
              <span class="dim">evidence level</span>
              <span class="chip ${level === "minimal" ? "chip--warning" : ""}" style="margin-left:auto;font-size:11px">
                ${esc(level)}${level === "minimal" ? " — both sides are bare stubs" : ""}
              </span>
            </div>`;
        }
      }

      // For a web-verification review, llm_explanation is never populated
      // (that field is written by the SEPARATE nightly review_explainer job,
      // which only runs for duplicate-matcher reviews) — so the banner
      // always read "No AI explanation yet" even though the model's own
      // verdict summary (which can explicitly call out a conflict, like
      // "Boston vs. Greece") was sitting right there in evidence, unused.
      const explanation = rv.llm_explanation || rawEvidence.web_verdict?.summary || null;
      const explanationLabel = rv.llm_explanation ? "🤖 AI explanation (not a decision)" : "🌐 Web-verification summary";

      detailEl.innerHTML = `
        <div class="stack" style="gap:16px">
          <div class="row">
            <span style="font-size:18px">${risk.mark}</span>
            <span class="card__title" style="font-size:15px">${TYPE_LABEL[rv.review_type]}</span>
            <span class="chip ${risk.chip}">${risk.label}</span>
            <span class="dim" style="margin-left:auto;font-size:12px">via ${esc(rv.source, "unknown source")}</span>
          </div>

          ${explanation ? `
            <div class="card" style="background:var(--surface-2)">
              <div class="dim" style="font-size:11px;text-transform:uppercase;letter-spacing:.06em;margin-bottom:6px">${explanationLabel}</div>
              <div style="font-size:13px;line-height:1.5">${esc(explanation)}</div>
            </div>` : `<div class="dim" style="font-size:12px">No AI explanation yet — added nightly at 02:00</div>`}

          ${rawEvidence.held_because ? `
            <div class="card" style="border-color:var(--warning)">
              <div class="dim" style="font-size:11px;text-transform:uppercase;letter-spacing:.06em;margin-bottom:6px">Why this wasn't merged automatically</div>
              <div style="font-size:13px;line-height:1.5">${/contains the other/.test(rawEvidence.held_because) ? "" : "Same name, but "}${esc(rawEvidence.held_because)}. Decide: merge if it is one company, keep separate if not.</div>
            </div>` : ""}

          ${bodyHtml}

          <div class="card">
            <div class="card__head"><span class="card__title">${isWebVerification ? "Evidence" : "Match evidence"}</span></div>
            <div class="stack" style="gap:8px">${evidenceRows || '<div class="dim" style="font-size:12px">No evidence recorded</div>'}</div>
          </div>

          ${isPending ? `
            <div class="row wrap" style="gap:10px">
              <button class="btn btn--primary" id="approve-btn">
                ✅ Merge — same company
              </button>
              <button class="btn btn--danger" id="reject-btn">
                ✋ Keep separate — different
              </button>
              ${rv.review_type === "possible_duplicate" && rv.incoming_id ? `
                <button class="btn" id="merge-fields-btn" title="Choose field by field which value survives. Reversible.">
                  ⚖️ Merge field by field…
                </button>` : ""}
            </div>` : `
            <div class="row wrap" style="gap:10px;align-items:center">
              <span class="chip">Already ${esc(rv.status)}</span>
              ${rv.status === "approved" ? `
                <button class="btn btn--ghost btn--sm" id="undo-merge-btn" title="Reinsert the deleted record from this review's saved snapshot; the record it was merged into is left as-is">
                  ↩️ Undo merge
                </button>` : ""}
            </div>`}
        </div>`;

      detailEl.querySelector("#merge-fields-btn")?.addEventListener("click", () => openMergeScreen(entry.id));
      detailEl.querySelector("#approve-btn")?.addEventListener("click", () => act("approve", entry.id));
      detailEl.querySelector("#reject-btn")?.addEventListener("click", () => act("reject", entry.id));
      detailEl.querySelector("#delete-master-btn")?.addEventListener("click", () =>
        act("delete", entry.id, "master", rv.master_name || rv.master?.name));
      detailEl.querySelector("#delete-incoming-btn")?.addEventListener("click", () =>
        act("delete", entry.id, "incoming", rv.incoming_name || rv.incoming?.name));
      detailEl.querySelector("#undo-merge-btn")?.addEventListener("click", () =>
        act("undo-merge", entry.id, null, rv.incoming_name || rv.incoming?.name));
    }

    async function act(kind, reviewId, target, recordName) {
      let block = false, reason = null;
      const id = reviewId || state.selectedId;
      if (state.busy || !id) return;
      if (kind === "delete") {
        const label = recordName ? `"${recordName}"` : "this record";
        reason = await askReason(`Delete ${label}? This removes it from the database — not a merge, not a reject.`);
        if (!reason) return;
        // Deleting alone lets the next crawl bring it straight back.
        block = confirmAction(`Is ${label} NOT a startup (an incubator, a large company, an association…)?\n\nOK = never add it again.\nCancel = just delete it this once.`);
      }
      if (kind === "undo-merge") {
        const label = recordName ? `"${recordName}"` : "the merged-away record";
        if (!confirmAction(`Undo this merge? ${label} will be reinserted as its own record from the review's saved data. The record it was merged into is left as-is.`)) return;
      }
      state.busy = true;
      try {
        if (kind === "approve") await api.approveReview(id);
        else if (kind === "reject") await api.rejectReview(id);
        else if (kind === "undo-merge") await api.undoMerge(id);
        else await api.deleteReview(id, target, block, reason);
        if (kind === "delete") loadBlocked();
        if (kind === "reject") loadRejected();   // a "Not a startup" lands in Kept out
        toast(
          kind === "approve" ? "Approved" :
          kind === "reject" ? "Rejected — won't be flagged again" :
          kind === "undo-merge" ? "Merge undone — record restored" :
          (block ? "Deleted and blocked — won't be added again" : "Deleted")
        );
        await loadCounts();
        await loadList();
      } catch (err) {
        toast(`${kind === "approve" ? "Approve" : kind === "reject" ? "Reject" : kind === "undo-merge" ? "Undo" : "Delete"} failed: ${err.message}`, "error");
      } finally {
        state.busy = false;
      }
    }

    /* ── Keyboard shortcuts: j/k navigate, a approve, r reject ──────────── */
    function onKeydown(e) {
      if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
      if (!state.reviews.length) return;
      const idx = state.reviews.findIndex((r) => r.entryId === state.selectedId);

      if (e.key === "j" || e.key === "ArrowDown") {
        e.preventDefault();
        state.selectedId = state.reviews[Math.min(idx + 1, state.reviews.length - 1)].entryId;
        renderList(); renderDetail();
      } else if (e.key === "k" || e.key === "ArrowUp") {
        e.preventDefault();
        state.selectedId = state.reviews[Math.max(idx - 1, 0)].entryId;
        renderList(); renderDetail();
      } else if (e.key === "a" || e.key === "r") {
        // Grouped (field_update) entries don't have a single approve/reject
        // action — the per-field picker is the only way to resolve them.
        const entry = state.reviews[idx];
        if (entry && entry.kind === "single") act(e.key === "a" ? "approve" : "reject", entry.id);
      }
    }
    document.addEventListener("keydown", onKeydown);
    const stopEsc = clearOnEscape(state.selectedIds, renderList);

    forget("reviews:counts"); forget("reviews:tabs"); forget("reviews:list");
    mountBatchRow();
    loadResolverCard();
    loadCounts();
    loadList();

    // Poll the list (not the detail — avoid yanking focus/scroll from an open
    // detail panel) so new reviews appear without a manual refresh.
    loadBlocked();
    loadRejected();
    const stopPoll = poll(() => { loadCounts(); loadList(true); }, 10000, { immediate: false });

    return () => {
      document.removeEventListener("keydown", onKeydown);
      stopEsc();
      stopPoll();
      clearTimeout(cleanupTimer);
      clearTimeout(fullTimer);
    };
  },
};
