/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — ⌘K command palette
   Jump to any page or run a common action without touching the mouse —
   or type a startup's name: matching startups appear first and open in
   Browse (27 Oct 2026).
   ══════════════════════════════════════════════════════════════════════════ */

import { navigate, toast } from "./router.js";

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function buildCommands(api) {
  return [
    { label: "Go to Overview", hint: "page", run: () => navigate("#/overview") },
    { label: "Search credits left (Exa, Tavily, Serper)", hint: "page", run: () => navigate("#/overview") },
    { label: "Go to Browse & Search", hint: "page", run: () => navigate("#/browse") },
    { label: "Ask HubDrive — paste a partner request", hint: "page", run: () => navigate("#/ask") },
    { label: "Use cases — every partner request and its board", hint: "page", run: () => navigate("#/usecases") },
    { label: "Go to Review Inbox", hint: "page", run: () => navigate("#/reviews") },
    { label: "Go to Ingestion Control", hint: "page", run: () => navigate("#/ingestion") },
    { label: "Go to Sources", hint: "page", run: () => navigate("#/sources") },
    { label: "Go to Regionale Unternehmen", hint: "page", run: () => navigate("#/regional") },
    { label: "Go to One-Pager", hint: "page", run: () => navigate("#/onepager") },
    { label: "User guide — how HubDrive works", hint: "help", run: () => navigate("#/guide") },
    { label: "Go to Activity — who changed what", hint: "page", run: () => navigate("#/activity") },
    { label: "Go to Trash — restore something deleted", hint: "page", run: () => navigate("#/trash") },
    { label: "Go to People — who may sign in (admins)", hint: "page", run: () => navigate("#/people") },
    {
      label: "Run full ingestion sweep", hint: "action",
      run: async () => { await api.runAll(); toast("Full sweep started"); navigate("#/ingestion"); },
    },
    {
      label: "Toggle light / dark theme", hint: "action",
      run: () => document.getElementById("theme-btn").click(),
    },
  ];
}

export function initPalette(api) {
  const overlay = document.getElementById("palette-overlay");
  const input = document.getElementById("palette-input");
  const list = document.getElementById("palette-list");
  const commands = buildCommands(api);
  let filtered = commands;
  let activeIdx = 0;

  function render() {
    if (!filtered.length) {
      list.innerHTML = `<div class="palette__empty">No matching command</div>`;
      return;
    }
    list.innerHTML = filtered.map((c, i) => `
      <div class="palette__item ${i === activeIdx ? "is-active" : ""}" data-idx="${i}">
        <span class="grow">${escapeHtml(c.label)}</span>
        <span class="dim">${c.hint}</span>
      </div>`).join("");
    list.querySelectorAll("[data-idx]").forEach((el) =>
      el.addEventListener("mousemove", () => { activeIdx = Number(el.dataset.idx); render(); }));
    list.querySelectorAll("[data-idx]").forEach((el) =>
      el.addEventListener("click", () => execute(filtered[Number(el.dataset.idx)])));
  }

  function execute(cmd) {
    close();
    cmd?.run();
  }

  function open() {
    overlay.classList.remove("hidden");
    input.value = "";
    filtered = commands;
    activeIdx = 0;
    render();
    setTimeout(() => input.focus(), 0);
  }

  function close() {
    overlay.classList.add("hidden");
  }

  let seq = 0, timer = null;
  input.addEventListener("input", () => {
    const raw = input.value.trim();
    const q = raw.toLowerCase();
    const matching = commands.filter((c) => c.label.toLowerCase().includes(q));
    const searchAll = raw ? [{ label: `Search all startups for “${raw}”`, hint: "search",
                               run: () => navigate(`#/browse?q=${encodeURIComponent(raw)}`) }] : [];
    filtered = [...matching, ...searchAll];
    activeIdx = 0;
    render();
    clearTimeout(timer);
    if (raw.length < 2) return;
    const mine = ++seq;
    timer = setTimeout(async () => {
      let res;
      try { res = await api.suggestStartups(raw, 6); } catch { return; }
      if (mine !== seq) return;               // typed on since
      const startups = (res.results || []).map((r) => ({
        label: r.name, hint: r.how === "fuzzy" ? "startup · close spelling" : "startup",
        run: () => navigate(`#/browse?q=${encodeURIComponent(r.name)}`),
      }));
      filtered = [...startups, ...matching, ...searchAll];
      activeIdx = 0;
      render();
    }, 120);
  });

  input.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") { e.preventDefault(); activeIdx = Math.min(activeIdx + 1, filtered.length - 1); render(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); activeIdx = Math.max(activeIdx - 1, 0); render(); }
    else if (e.key === "Enter") { e.preventDefault(); execute(filtered[activeIdx]); }
    else if (e.key === "Escape") { close(); }
  });

  overlay.addEventListener("click", (e) => { if (e.target === overlay) close(); });
  document.getElementById("palette-btn").addEventListener("click", open);

  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      overlay.classList.contains("hidden") ? open() : close();
    }
  });
}
