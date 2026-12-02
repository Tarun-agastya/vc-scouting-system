/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Bootstrap
   Wires the shell (theme, health, nav badges) and registers the views.
   ══════════════════════════════════════════════════════════════════════════ */

import { startTranslating, mountLangSwitch } from "./i18n.js";
import { api } from "./api.js";
import { register, startRouter, poll, navigate } from "./router.js";
import { initPalette } from "./palette.js";

import overview from "./views/overview.js";
import browse from "./views/browse.js";
import reviews from "./views/reviews.js";
import ingestion from "./views/ingestion.js";
import sources from "./views/sources.js";
import regional from "./views/regional.js";
import onepager from "./views/onepager.js";
import guide from "./views/guide.js";
import activity from "./views/activity.js";
import trash from "./views/trash.js";
import ask from "./views/ask.js";
import usecases from "./views/usecases.js";
import people from "./views/people.js";

/* ── Language: German or English, before any view draws (i18n.js) ──────── */
startTranslating();
mountLangSwitch();

/* ── Theme (persisted; falls back to the OS preference) ─────────────────── */
const THEME_KEY = "scout.theme";
function applyTheme(t) {
  if (t) document.documentElement.setAttribute("data-theme", t);
  else document.documentElement.removeAttribute("data-theme");
}
applyTheme(localStorage.getItem(THEME_KEY));

document.getElementById("theme-btn").addEventListener("click", () => {
  const current = document.documentElement.getAttribute("data-theme")
    || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
  const next = current === "dark" ? "light" : "dark";
  localStorage.setItem(THEME_KEY, next);
  applyTheme(next);
});

/* ── Narrow-window menu ─────────────────────────────────────────────────────
   Below 900px the sidebar slides in over the page from the ☰ button (CSS
   shows the button only there). It closes on navigation (router.js), on a
   click beside it, and on Escape — never a dead end. */
const menuBtn = document.getElementById("menu-btn");
const setNav = (open) => {
  document.body.classList.toggle("nav-open", open);
  menuBtn.setAttribute("aria-expanded", String(open));
};
menuBtn.addEventListener("click", () => setNav(!document.body.classList.contains("nav-open")));
document.getElementById("nav-backdrop").addEventListener("click", () => setNav(false));
addEventListener("keydown", (e) => {
  if (e.key === "Escape" && document.body.classList.contains("nav-open")) setNav(false);
});

/* ── Routes ─────────────────────────────────────────────────────────────── */
register("overview", overview);
register("browse", browse);
register("reviews", reviews);
register("ingestion", ingestion);
register("sources", sources);
register("regional", regional);
register("onepager", onepager);
register("guide", guide);
register("activity", activity);
register("trash", trash);
register("ask", ask);
register("usecases", usecases);
register("people", people);

/* ── Command palette + manual refresh ─────────────────────────────────────
   Refresh re-navigates to the current hash; router.navigate() force-resolves
   even when the hash is unchanged, so this re-mounts the active view. */
initPalette(api);
document.getElementById("refresh-btn").addEventListener("click", () => {
  navigate(location.hash || "#/overview");
});

startRouter();

/* ── Who is signed in ─────────────────────────────────────────────────────
   Everyone signs in (Dec 2026, api/identity.py); a 401 from any call sends
   the browser to signin.html (api.js). Members don't see admin-only buttons
   and pages ([data-admin-only]); the API refuses those for them anyway. */
api.whoami().then((me) => {
  document.body.dataset.role = me.role;
  document.getElementById("topbar-user").textContent = me.name;
}).catch(() => {});

document.getElementById("signout-btn").addEventListener("click", async () => {
  try { await api.signOut(); } catch { /* signed out already */ }
  location.replace("signin.html");
});

/* ── Shell-wide status: health, pending-review badge, ingestion dot ──────
   One poll drives the whole chrome, so every page shows a live pending count
   and whether a run is in flight — without each view re-polling. */
const healthDot = document.getElementById("health-dot");
const healthText = document.getElementById("health-text");
const reviewBadge = document.getElementById("nav-review-count");
const ingestDot = document.getElementById("nav-ingest-dot");
const activityBadge = document.getElementById("nav-activity-count");
const trashBadge = document.getElementById("nav-trash-count");

poll(async () => {
  // All three in PARALLEL, not one-after-another. These are independent reads;
  // awaiting them in sequence made the shell's own refresh cost three serial
  // round trips every 5 seconds on every page. A backend that's down fails all
  // three effectively instantly (connection refused), so nothing is gained by
  // gating the other two behind health.
  const [health, counts, ingest, activity] = await Promise.allSettled([
    api.health(),
    // reviewCounts, NOT listReviews({limit:200}). Measured 16 Aug: the old
    // call pulled up to 200 FULL review objects — 84.7 KB, ~440 bytes/row —
    // every 5 seconds on every page, and then read exactly one integer off
    // it (`total`) for the nav badge. /reviews/counts answers the same
    // question from a SQL aggregate in 0.1 KB. Over an 8-hour day with the
    // dashboard open that is ~490 MB of transfer and 5,760 pointless
    // 200-row serialisations saved.
    api.reviewCounts("pending"),
    api.ingestionStatus(),
    // What other people changed or deleted since you last opened Activity,
    // and how much is in the Trash (two COUNTs).
    api.activityUnseen(),
  ]);

  if (health.status === "fulfilled") {
    // Steady, not pulsing: this dot is on every page all day, and a
    // never-ending animation keeps the screen (and a remote session) busy.
    healthDot.className = "dot dot--ok";
    healthText.textContent = `${health.value.startups_in_db} startups`;
    healthDot.parentElement.title = healthText.textContent;   // the icon-only sidebar shows just the dot
  } else {
    healthDot.className = "dot dot--error";
    healthText.textContent = "backend offline";
    healthDot.parentElement.title = healthText.textContent;
    return; // everything below would only render stale chrome
  }

  if (counts.status === "fulfilled") {
    const n = counts.value.total ?? 0;
    reviewBadge.textContent = n;
    reviewBadge.classList.toggle("hidden", n === 0);
  }

  if (activity.status === "fulfilled") {
    const { new: fresh = 0, trash = 0 } = activity.value;
    activityBadge.textContent = fresh;
    activityBadge.classList.toggle("hidden", fresh === 0);
    trashBadge.textContent = trash;
    trashBadge.classList.toggle("hidden", trash === 0);
  }

  if (ingest.status === "fulfilled") {
    const running = !!ingest.value.current_run;
    ingestDot.className = `dot ${running ? "dot--live" : "dot--idle"}`;
    ingestDot.classList.toggle("hidden", !running);
    ingestDot.title = running ? `Running: ${ingest.value.current_run.source}` : "";
  }
}, 5000);
