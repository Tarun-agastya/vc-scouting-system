/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Hash router + shared UI primitives (toasts, confirm)
   Hash routing (#/browse) needs no server rewrite rules — StaticFiles just
   serves index.html and the browser handles the rest.
   ══════════════════════════════════════════════════════════════════════════ */

const routes = new Map();
let currentCleanup = null;

/** register("browse", { title, mount(el, params) -> optional cleanup fn }) */
export function register(name, view) {
  routes.set(name, view);
}

export function navigate(hash) {
  if (location.hash === hash) resolve();
  else location.hash = hash;
}

/** "#/browse?q=ai" -> { name: "browse", params: {q: "ai"} } */
function parse() {
  const raw = location.hash.replace(/^#\/?/, "") || "overview";
  const [name, query = ""] = raw.split("?");
  return { name: name || "overview", params: Object.fromEntries(new URLSearchParams(query)) };
}

async function resolve() {
  const { name, params } = parse();
  const view = routes.get(name) || routes.get("overview");

  // Tear down the previous view (stops its polling timers etc.)
  if (typeof currentCleanup === "function") {
    try { currentCleanup(); } catch { /* never let cleanup break navigation */ }
  }
  currentCleanup = null;

  document.querySelectorAll(".nav__item").forEach((el) =>
    el.classList.toggle("is-active", el.dataset.route === name));
  document.getElementById("topbar-title").textContent = view.title || "";
  document.body.classList.remove("nav-open");      // a narrow window's menu closes on navigation

  const el = document.getElementById("view");
  el.innerHTML = `<div class="row" style="padding:40px;justify-content:center">
                    <span class="spinner"></span></div>`;
  try {
    currentCleanup = (await view.mount(el, params)) || null;
  } catch (err) {
    el.innerHTML = `<div class="empty">
        <div class="empty__title">Something went wrong</div>
        <div>${err.message}</div>
      </div>`;
  }
}

export function startRouter() {
  window.addEventListener("hashchange", resolve);
  resolve();
}

/* ── Toasts ─────────────────────────────────────────────────────────────── */

/** onClick is optional — used by Q2's bulk verify/recheck to jump straight to
 *  the Review Inbox pre-filtered to the batch that was just queued. Message
 *  stays plain text (textContent), so this stays XSS-safe like every other
 *  toast call. */
export function toast(message, kind = "ok", onClick) {
  const wrap = document.getElementById("toasts");
  const el = document.createElement("div");
  el.className = `toast ${kind === "error" ? "toast--error" : ""}`;
  el.textContent = message;
  if (onClick) {
    el.style.cursor = "pointer";
    el.addEventListener("click", onClick);
  }
  wrap.appendChild(el);
  setTimeout(() => el.remove(), onClick ? 8000 : kind === "error" ? 6000 : 3200);
}

/* ── Recent batches (Q2) ────────────────────────────────────────────────────
   A human-selected bulk verify/recheck queues under a real run_id (see
   api.recheckSelected / api.webVerifySelected), but the trigger endpoints are
   fire-and-forget and don't return it synchronously — Browse discovers it by
   polling /ingestion/status right after triggering. Stashing the last few
   batches here (localStorage, survives navigation/reload) is what lets the
   Review Inbox offer a "recent batches" picker instead of forcing a raw
   run_id paste. */
const BATCHES_KEY = "scout_recent_batches";
const MAX_BATCHES = 8;

export function recordBatch(batch) {
  const list = getRecentBatches();
  list.unshift({ ...batch, ts: new Date().toISOString() });
  localStorage.setItem(BATCHES_KEY, JSON.stringify(list.slice(0, MAX_BATCHES)));
}

export function getRecentBatches() {
  try {
    return JSON.parse(localStorage.getItem(BATCHES_KEY) || "[]");
  } catch {
    return [];
  }
}

/* ── Confirm dialog (native, but centralised so it's swappable) ─────────── */

export function confirmAction(message) {
  return window.confirm(message);
}

/* ── Poller: interval that pauses when the tab is hidden ──────────────────
   `ms` may be a number OR a function returning one, re-read after every tick.
   That lets a view poll fast only while it has a reason to — the Ingestion
   page needs 2s counters during a run but was still hammering 4 endpoints
   every 2s when nothing was running at all (measured 16 Aug). A fixed
   interval can't express "fast while it matters, idle otherwise". */

export function poll(fn, ms, { immediate = true } = {}) {
  let stopped = false;
  let timer = null;

  const delayOf = () => {
    try {
      return typeof ms === "function" ? ms() : ms;
    } catch {
      return 5000; // a broken interval callback must never stop the poller
    }
  };
  const tick = async () => {
    if (stopped) return;
    if (!document.hidden) {
      try { await fn(); } catch { /* transient errors shouldn't kill the poller */ }
    }
    if (stopped) return;
    timer = setTimeout(tick, delayOf());
  };
  // immediate:false when the view has just loaded the same data itself —
  // otherwise every page fetched everything twice on open (measured 11 Nov:
  // Reviews' 82 KB duplicate groups, Regional's stats, the one-pager list).
  if (immediate) tick();
  else timer = setTimeout(tick, delayOf());

  return () => { stopped = true; if (timer) clearTimeout(timer); };
}

/* ── Redraw only on change ────────────────────────────────────────────────
   A poll that rebuilds the page with identical data still costs: scroll
   position and open dropdowns reset, hover flickers, and over a remote
   desktop (TeamViewer) the whole screen is re-sent. `changed(key, data)` is
   true only when `data` differs from what the same key saw last time. */
const lastSeen = new Map();

export function changed(key, data) {
  const sig = JSON.stringify(data);
  if (lastSeen.get(key) === sig) return false;
  lastSeen.set(key, sig);
  return true;
}

export function forget(key) {
  lastSeen.delete(key);
}
