/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Overview (home)
   KPI tiles + charts + recent activity, aggregated client-side from the
   existing /scout/list, /reviews, /ingestion/status, /sources endpoints.
   91 records today — pulling up to 1000 and aggregating in the browser is
   cheap and avoids adding a stats endpoint the backend doesn't need yet.
   ══════════════════════════════════════════════════════════════════════════ */

import { api, fmt, esc } from "../api.js";
import { navigate, poll } from "../router.js";
import { hBarChart, donutChart, areaChart } from "../charts.js";

const TIERS = [
  ["PRIORITY", "Priority", "var(--brand-lime)"],
  ["HIGH_QUALITY_LEAD", "High-quality lead", "var(--brand-lime-dim)"],
  ["INTERESTING", "Interesting", "var(--info)"],
  ["EARLY_DISCOVERY", "Early discovery", "var(--warning)"],
  ["WEAK_SIGNAL", "Weak signal", "var(--ink-3)"],
];

function toDateKey(iso) {
  if (!iso) return null;
  const d = new Date(iso.endsWith?.("Z") ? iso : iso + "Z");
  if (isNaN(d)) return null;
  return d.toISOString().slice(0, 10);
}

function topN(counts, n = 6) {
  return Object.entries(counts)
    .sort((a, b) => b[1] - a[1])
    .slice(0, n);
}

function kpiTile({ label, value, meta, accent, route }) {
  const div = document.createElement("div");
  div.className = `kpi${accent ? " kpi--accent" : ""}`;
  div.innerHTML = `
    <div class="kpi__label">${esc(label)}</div>
    <div class="kpi__value">${esc(value)}</div>
    ${meta ? `<div class="kpi__meta">${meta}</div>` : ""}`;
  if (route) div.addEventListener("click", () => navigate(route));
  return div;
}

/* ── Search credits (27 Oct 2026) ─────────────────────────────────────────
   What each paid web-search provider has left, so nobody finds out from a
   failed search. Tavily and Serper report their real balance; Exa has no
   balance API, so its figure is an estimate and says so. */
function creditBar(left, limit) {
  const pct = limit ? Math.max(0, Math.min(100, (left / limit) * 100)) : 0;
  const color = pct === 0 ? "var(--danger)" : pct < 20 ? "var(--warning)" : "var(--success)";
  return `<div style="height:6px;border-radius:3px;background:var(--surface-2);overflow:hidden;margin:8px 0 6px">
    <div style="height:100%;width:${pct.toFixed(1)}%;background:${color}"></div></div>`;
}

function creditTile(name, p, body) {
  if (!p || !p.configured) {
    return `<div class="kpi"><div class="kpi__label">${name}</div>
      <div class="kpi__value dim" style="font-size:18px">Not set up</div>
      <div class="kpi__meta">no API key in .env</div></div>`;
  }
  if (p.ok === false) {
    return `<div class="kpi"><div class="kpi__label">${name}</div>
      <div class="kpi__value" style="font-size:18px">Unknown</div>
      <div class="kpi__meta">couldn't reach ${name} (${esc(p.error || "error")})</div></div>`;
  }
  return `<div class="kpi">${body}</div>`;
}

function renderCredits(card, c) {
  const { exa, tavily, serper } = c.providers;
  const m = c.this_month;
  const empty = (n) => (n === 0 ? ` <span class="chip chip--danger" style="font-size:10.5px">used up</span>` : "");
  card.innerHTML = `
    <div class="card__head">
      <span class="card__title">Web-search credits</span>
      <span class="dim" style="font-size:12px">paid ones are tried in this order: ${c.order.map(esc).join(" → ")} ·
        free search ${c.free_search_up ? `<span style="color:var(--success)">up</span>` : `<strong style="color:var(--danger)">down</strong>`}
        · checked ${fmt.dateTime(c.checked_at)}</span>
      <button class="btn btn--ghost btn--sm" id="credits-refresh" style="margin-left:auto">↻ Check now</button>
    </div>
    <div class="kpis" style="margin-top:4px">
      ${creditTile("Exa", exa, exa.configured ? `
        <div class="kpi__label">Exa · estimate</div>
        <div class="kpi__value">$${exa.left_usd.toFixed(2)}${empty(exa.left_searches)}</div>
        ${creditBar(exa.left_usd, exa.credit_usd)}
        <div class="kpi__meta">≈ ${fmt.num(exa.left_searches)} searches left of $${exa.credit_usd} credit ·
          this month $${(m.pipeline.exa_usd + m.one_pager.exa_usd).toFixed(2)}
          (cap $${m.pipeline.exa_cap_usd} scouting) ·
          <a href="https://dashboard.exa.ai" target="_blank" rel="noopener noreferrer">exact balance ↗</a></div>` : "")}
      ${creditTile("Tavily", tavily, tavily.configured ? `
        <div class="kpi__label">Tavily · ${esc(tavily.plan || "plan")}</div>
        <div class="kpi__value">${fmt.num(tavily.left)}${empty(tavily.left)}</div>
        ${creditBar(tavily.left, tavily.limit)}
        <div class="kpi__meta">of ${fmt.num(tavily.limit)} credits this month · refills monthly ·
          one-pagers used ${fmt.num(m.one_pager.tavily)}</div>` : "")}
      ${creditTile("Serper", serper, serper.configured ? `
        <div class="kpi__label">Serper · one-time</div>
        <div class="kpi__value">${fmt.num(serper.left)}${empty(serper.left)}</div>
        ${creditBar(serper.left, serper.limit)}
        <div class="kpi__meta">of ${fmt.num(serper.limit)} — never refills, so it is used last ·
          this month ${fmt.num(m.pipeline.serper + m.one_pager.serper)} (cap ${m.pipeline.serper_cap} scouting)</div>` : "")}
    </div>`;
  card.querySelector("#credits-refresh").addEventListener("click", async (e) => {
    e.target.disabled = true;
    try { renderCredits(card, await api.searchCredits(true)); }
    catch { e.target.disabled = false; }
  });
}

function skeletonGrid(n, cls) {
  return `<div class="${cls}">${Array.from({ length: n })
    .map(() => `<div class="skeleton" style="height:96px"></div>`).join("")}</div>`;
}

export default {
  title: "Overview",

  async mount(el) {
    el.innerHTML = `
      <div class="stack">
        ${skeletonGrid(6, "kpis")}
        <div class="grid-2">
          <div class="skeleton" style="height:220px"></div>
          <div class="skeleton" style="height:220px"></div>
        </div>
      </div>`;

    const render = async () => {
      let startups, reviews, status, sources, verification;
      try {
        [startups, reviews, status, sources, verification] = await Promise.all([
          api.listStartups({ limit: 1000, sort: "created_at", order: "desc" }),
          api.listReviews({ status: "pending", limit: 1 }),
          api.ingestionStatus(),
          api.listSources(),
          api.verificationStatus().catch(() => null), // non-fatal — the tile just shows "—"
        ]);
      } catch (err) {
        el.innerHTML = `<div class="empty"><div class="empty__title">Couldn't load the overview</div>
                         <div>${esc(err.message)}</div></div>`;
        return;
      }

      const rows = startups.startups || [];
      const now = Date.now();
      const sevenDaysAgo = now - 7 * 86400 * 1000;
      const new7d = rows.filter((s) => {
        const d = s.created_at ? new Date(s.created_at.endsWith?.("Z") ? s.created_at : s.created_at + "Z") : null;
        return d && !isNaN(d) && d.getTime() >= sevenDaysAgo;
      }).length;

      // ── Tier distribution ──────────────────────────────────────────────
      const tierCounts = Object.fromEntries(TIERS.map(([k]) => [k, 0]));
      let unscored = 0;
      for (const s of rows) {
        if (s.score_tier && tierCounts[s.score_tier] !== undefined) tierCounts[s.score_tier]++;
        else unscored++;
      }

      // ── Growth over the last 14 days ───────────────────────────────────
      const days = [];
      for (let i = 13; i >= 0; i--) {
        const d = new Date(now - i * 86400 * 1000);
        days.push(d.toISOString().slice(0, 10));
      }
      const byDay = Object.fromEntries(days.map((d) => [d, 0]));
      for (const s of rows) {
        const key = toDateKey(s.created_at);
        if (key && key in byDay) byDay[key]++;
      }

      // ── Top industries / countries ─────────────────────────────────────
      const industryCounts = {}, countryCounts = {};
      for (const s of rows) {
        if (s.industry) industryCounts[s.industry] = (industryCounts[s.industry] || 0) + 1;
        if (s.country) countryCounts[s.country] = (countryCounts[s.country] || 0) + 1;
      }
      const topIndustries = topN(industryCounts);
      const topCountries = topN(countryCounts);

      // ── Ingestion / sources KPIs ────────────────────────────────────────
      const running = status.current_run;
      const lastRun = status.last_run;
      const sourceCount = (sources?.rss_feeds?.length || 0) + (sources?.web_sources?.length || 0);

      el.innerHTML = "";

      // KPI row
      const kpis = document.createElement("div");
      kpis.className = "kpis";
      kpis.append(
        kpiTile({ label: "Total startups", value: fmt.num(startups.total), accent: true, route: "#/browse" }),
        kpiTile({ label: "New (7 days)", value: fmt.num(new7d), meta: "since last week", route: "#/browse" }),
        kpiTile({
          label: "Pending reviews", value: fmt.num(reviews.total),
          meta: reviews.total ? "needs attention" : "all clear", route: "#/reviews",
        }),
        kpiTile({
          label: "Needs verification",
          value: fmt.num(verification?.overall?.unverified ?? 0),
          meta: verification
            ? `${fmt.num(verification.no_source_excerpt ?? 0)} need web-verify · ${fmt.num(verification.overall?.flagged ?? 0)} flagged`
            : "—",
          route: "#/ingestion",
        }),
        kpiTile({
          label: "Ingestion",
          value: running ? "Running" : "Idle",
          meta: running
            ? `<span class="row" style="gap:5px"><span class="dot dot--live"></span>${esc(running.source)}</span>`
            : lastRun ? `last: ${esc(lastRun.source)} (${lastRun.status})` : "no runs yet",
          route: "#/ingestion",
        }),
        kpiTile({ label: "Sources", value: fmt.num(sourceCount), meta: "RSS + web", route: "#/sources" }),
        kpiTile({
          label: "GPU", value: status.gpu_locked ? "Busy" : "Idle",
          meta: status.gpu_locked ? "extraction/reasoning in progress" : "available", route: "#/ingestion",
        }),
      );
      el.appendChild(kpis);

      // Paid search credits — fetched on its own so a provider being
      // unreachable can never break the rest of the overview.
      const creditsCard = document.createElement("div");
      creditsCard.className = "card";
      creditsCard.id = "credits-card";
      creditsCard.style.marginTop = "var(--gap)";
      creditsCard.innerHTML = `<div class="card__head"><span class="card__title">Web-search credits</span>
        <span class="dim" style="font-size:12px">checking…</span></div>`;
      el.appendChild(creditsCard);
      api.searchCredits().then((c) => renderCredits(creditsCard, c)).catch((err) => {
        creditsCard.innerHTML = `<div class="card__head"><span class="card__title">Web-search credits</span>
          <span class="dim" style="font-size:12px">couldn't check: ${esc(err.message)}</span></div>`;
      });

      // Charts row 1: tier donut + growth
      const chartsRow1 = document.createElement("div");
      chartsRow1.className = "grid-2";
      chartsRow1.style.marginTop = "var(--gap)";

      const tierCard = document.createElement("div");
      tierCard.className = "card";
      tierCard.innerHTML = `<div class="card__head"><span class="card__title">Score tier distribution</span></div>
                             <div id="chart-tiers"></div>`;
      const growthCard = document.createElement("div");
      growthCard.className = "card";
      growthCard.innerHTML = `<div class="card__head"><span class="card__title">New startups — last 14 days</span></div>
                               <div id="chart-growth"></div>`;
      chartsRow1.append(tierCard, growthCard);
      el.appendChild(chartsRow1);

      const tierLabels = [...TIERS.map(([, label]) => label), ...(unscored ? ["Unscored"] : [])];
      const tierValues = [...TIERS.map(([k]) => tierCounts[k]), ...(unscored ? [unscored] : [])];
      const tierColors = [...TIERS.map(([, , c]) => c), ...(unscored ? ["var(--border-2)"] : [])];
      donutChart(tierCard.querySelector("#chart-tiers"), { labels: tierLabels, values: tierValues, colors: tierColors });
      areaChart(growthCard.querySelector("#chart-growth"), {
        labels: days.map((d) => d.slice(5)), // MM-DD
        values: days.map((d) => byDay[d]),
      });

      // Charts row 2: industries + countries
      const chartsRow2 = document.createElement("div");
      chartsRow2.className = "grid-2";
      chartsRow2.style.marginTop = "var(--gap)";

      const indCard = document.createElement("div");
      indCard.className = "card";
      indCard.innerHTML = `<div class="card__head"><span class="card__title">Top industries</span></div>
                            <div id="chart-industries"></div>`;
      const geoCard = document.createElement("div");
      geoCard.className = "card";
      geoCard.innerHTML = `<div class="card__head"><span class="card__title">Top countries</span></div>
                            <div id="chart-geo"></div>`;
      chartsRow2.append(indCard, geoCard);
      el.appendChild(chartsRow2);

      hBarChart(indCard.querySelector("#chart-industries"), {
        labels: topIndustries.map((x) => x[0]), values: topIndustries.map((x) => x[1]),
      });
      hBarChart(geoCard.querySelector("#chart-geo"), {
        labels: topCountries.map((x) => x[0]), values: topCountries.map((x) => x[1]),
      });

      // Activity row: recent runs + newest startups
      const actRow = document.createElement("div");
      actRow.className = "grid-2";
      actRow.style.marginTop = "var(--gap)";

      const runsCard = document.createElement("div");
      runsCard.className = "card";
      const recentRuns = (status.history || []).slice(0, 6);
      runsCard.innerHTML = `
        <div class="card__head">
          <span class="card__title">Recent ingestion runs</span>
          <span class="card__hint" style="margin-left:auto">
            <a href="#/ingestion" class="muted">View all →</a>
          </span>
        </div>
        ${recentRuns.length ? `<div class="stack" style="gap:8px">${recentRuns.map((r) => `
          <div class="row" style="font-size:13px">
            <span class="dot ${r.status === "running" ? "dot--live" : r.status === "failed" ? "dot--error" : "dot--idle"}"></span>
            <span class="truncate grow">${esc(r.source)}</span>
            <span class="chip">${esc(r.status)}</span>
            <span class="dim" style="font-size:11px">${fmt.dateTime(r.ended_at || r.started_at)}</span>
          </div>`).join("")}</div>`
          : `<div class="empty" style="padding:16px">No runs yet</div>`}`;

      const newestCard = document.createElement("div");
      newestCard.className = "card";
      const newest = rows.slice(0, 6);
      newestCard.innerHTML = `
        <div class="card__head">
          <span class="card__title">Newest startups</span>
          <span class="card__hint" style="margin-left:auto">
            <a href="#/browse" class="muted">Browse all →</a>
          </span>
        </div>
        ${newest.length ? `<div class="stack" style="gap:8px">${newest.map((s) => `
          <div class="row" style="font-size:13px">
            <span class="truncate grow">${esc(s.name)}</span>
            <span class="dim truncate" style="max-width:120px">${esc(s.industry || "—")}</span>
            <span class="dim" style="font-size:11px">${fmt.dateTime(s.created_at)}</span>
          </div>`).join("")}</div>`
          : `<div class="empty" style="padding:16px">No startups yet</div>`}`;

      actRow.append(runsCard, newestCard);
      el.appendChild(actRow);
    };

    return poll(render, 15000);
  },
};
