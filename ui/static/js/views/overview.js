/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — Overview (home)
   KPI tiles + charts + recent activity. The startup figures come from
   /scout/overview-stats (SQL aggregates over every record, ~1 KB); until
   11 Nov 2026 the page pulled the newest 1,000 records (846 KB) every 15 s,
   counted only those, and rebuilt itself even when nothing had changed.
   ══════════════════════════════════════════════════════════════════════════ */

import { api, fmt, esc } from "../api.js";
import { navigate, poll, changed, forget } from "../router.js";
import { hBarChart, donutChart, areaChart } from "../charts.js";

const TIERS = [
  ["PRIORITY", "Priority", "var(--meter)"],
  ["HIGH_QUALITY_LEAD", "High-quality lead", "var(--meter-2)"],
  ["INTERESTING", "Interesting", "var(--info)"],
  ["EARLY_DISCOVERY", "Early discovery", "var(--warning)"],
  ["WEAK_SIGNAL", "Weak signal", "var(--ink-3)"],
];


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

/* ── Company GPT (C5, Dec 2026) ────────────────────────────────────────────
   Whether HubDrive uses the company GPT (GPT-6 Luna, GT Hub's ChatGPT), for
   which jobs, and how much this month — the counts from the call log, never
   what was sent (reasoning/cloud_llm.py). Text stays in fixed sentences and
   numbers in their own elements, so the German translation finds them. */
function usedBar(used, limit) {
  const pct = limit ? Math.max(0, Math.min(100, (used / limit) * 100)) : 0;
  const color = pct >= 100 ? "var(--danger)" : pct >= 80 ? "var(--warning)" : "var(--success)";
  return `<div style="height:6px;border-radius:3px;background:var(--surface-2);overflow:hidden;margin:8px 0 6px">
    <div style="height:100%;width:${pct.toFixed(1)}%;background:${color}"></div></div>`;
}

function chars(n) {
  // 3.4M / 3,4M in German; 60M, not 60.0M
  const loc = document.documentElement.lang === "de" ? "de-DE" : "en-GB";
  return n >= 1e6 ? `${Number((n / 1e6).toFixed(1)).toLocaleString(loc)}M` : `${fmt.num(Math.round(n / 1000))}k`;
}

function renderCloud(card, s) {
  const m = s.month;
  const sentTo = s.tasks.filter((t) => t.routed);
  let state, chip;
  if (!s.enabled) { state = "Off"; chip = ""; }
  else if (!s.configured) { state = "Not set up"; chip = "chip--warning"; }
  else if (s.level === "pause") { state = "Budget used up"; chip = "chip--danger"; }
  else if (s.level === "downgrade") { state = "Saving mode"; chip = "chip--warning"; }
  else if (s.cooling_down) { state = "Resting after an error"; chip = "chip--warning"; }
  else if (sentTo.length) { state = "On"; chip = "chip--brand"; }
  else { state = "No job switched on"; chip = ""; }
  const used = s.enabled || m.calls > 0;
  card.innerHTML = `
    <div class="card__head">
      <span class="card__title">Company GPT</span>
      <span class="chip ${chip}">${esc(state)}</span>
      <span class="dim" style="font-size:12px;margin-left:auto">${esc(s.model)}</span>
    </div>
    ${!s.enabled ? `
      <p class="dim" style="margin:4px 0 0">All AI work runs on our own Mac. The company GPT is switched on job by job, and only after data protection has approved it.</p>` : ""}
    ${used ? `
    <div class="kpis" style="margin-top:8px">
      <div class="kpi"><div class="kpi__label">Spent this month</div>
        <div class="kpi__value">$${(s.spend.usd ?? 0).toFixed(2)}</div>
        ${usedBar(s.spend.usd ?? s.spend.budget_usd, s.spend.budget_usd)}
        <div class="kpi__meta">of $${fmt.num(s.spend.budget_usd)} a month</div>
        <div class="kpi__meta">${s.level === "ok" ? `smart jobs: ${esc(s.models.smart)} · volume: ${esc(s.models.fast)}`
          : s.level === "downgrade" ? `all jobs on ${esc(s.models.fast)} until the 1st`
          : "background jobs paused until the 1st"}</div></div>
      <div class="kpi"><div class="kpi__label">Calls this month</div>
        <div class="kpi__value">${fmt.num(m.calls)}</div>
        <div class="kpi__meta">${fmt.num(s.today.calls)} today · ${chars(m.chars_sent)} characters</div></div>
      <div class="kpi"><div class="kpi__label">Names replaced</div>
        <div class="kpi__value">${fmt.num(m.names_masked)}</div>
        <div class="kpi__meta">people's names swapped for placeholders before sending</div></div>
      <div class="kpi"><div class="kpi__label">Kept on our Mac</div>
        <div class="kpi__value">${fmt.num(m.refused_partner)}</div>
        <div class="kpi__meta">calls not sent because the text named a partner</div></div>
      <div class="kpi"><div class="kpi__label">Answered locally instead</div>
        <div class="kpi__value">${fmt.num(m.failed + m.stopped_budget)}</div>
        <div class="kpi__meta">the company GPT failed or the limit was reached</div></div>
    </div>` : ""}
    <div class="grid-2" style="margin-top:10px">
      <div>
        <div class="kpi__label">Jobs that use it</div>
        ${sentTo.length ? `<ul class="guide__list" style="margin:6px 0 0">${sentTo.map((t) =>
          `<li><span>${esc(t.label)}</span> <span class="dim">· ${fmt.num(t.calls_this_month)}</span></li>`).join("")}</ul>`
          : `<p class="dim" style="margin:6px 0 0">None.</p>`}
      </div>
      <div>
        <div class="kpi__label">Never sent</div>
        <ul class="guide__list" style="margin:6px 0 0">${s.never_sent.map((n) => `<li>${esc(n)}</li>`).join("")}</ul>
      </div>
    </div>
    ${s.last_error ? `<div class="dim" style="font-size:12px;margin-top:8px">Last error: <span>${esc(s.last_error.error)}</span> · <span>${esc(fmt.dateTime(s.last_error.at))}</span></div>` : ""}`;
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

    // Built once and moved into each redraw, so the credits keep their last
    // answer instead of flashing "checking…" and calling the providers every
    // 15 seconds. "↻ Check now" asks again.
    const creditsCard = document.createElement("div");
    creditsCard.className = "card";
    creditsCard.id = "credits-card";
    creditsCard.style.marginTop = "var(--gap)";
    creditsCard.innerHTML = `<div class="card__head"><span class="card__title">Web-search credits</span>
      <span class="dim" style="font-size:12px">checking…</span></div>`;
    api.searchCredits().then((c) => renderCredits(creditsCard, c)).catch((err) => {
      creditsCard.innerHTML = `<div class="card__head"><span class="card__title">Web-search credits</span>
        <span class="dim" style="font-size:12px">couldn't check: ${esc(err.message)}</span></div>`;
    });

    const cloudCard = document.createElement("div");
    cloudCard.className = "card";
    cloudCard.id = "cloud-card";
    cloudCard.style.marginTop = "var(--gap)";
    cloudCard.innerHTML = `<div class="card__head"><span class="card__title">Company GPT</span>
      <span class="dim" style="font-size:12px">checking…</span></div>`;
    api.cloudLlm().then((s) => renderCloud(cloudCard, s)).catch((err) => {
      cloudCard.innerHTML = `<div class="card__head"><span class="card__title">Company GPT</span>
        <span class="dim" style="font-size:12px">couldn't check: ${esc(err.message)}</span></div>`;
    });

    forget("overview");
    const render = async () => {
      let stats, reviews, status, sources, verification;
      try {
        [stats, reviews, status, sources, verification] = await Promise.all([
          api.overviewStats(),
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

      const now = Date.now();
      const new7d = stats.new_7d || 0;

      // ── Tier distribution (every record; unknown tiers count as unscored) ──
      const tierCounts = Object.fromEntries(TIERS.map(([k]) => [k, stats.tiers?.[k] || 0]));
      const unscored = Math.max(0, (stats.total || 0) - Object.values(tierCounts).reduce((a, b) => a + b, 0));

      // ── Growth over the last 14 days (UTC days, as stored) ─────────────────
      const days = [];
      for (let i = 13; i >= 0; i--) {
        const d = new Date(now - i * 86400 * 1000);
        days.push(d.toISOString().slice(0, 10));
      }
      const byDay = Object.fromEntries(days.map((d) => [d, stats.by_day?.[d] || 0]));

      const topIndustries = stats.top_industries || [];
      const topCountries = stats.top_countries || [];
      const rows = stats.newest || [];

      // ── Ingestion / sources KPIs ────────────────────────────────────────
      const running = status.current_run;
      const lastRun = status.last_run;
      const sourceCount = (sources?.rss_feeds?.length || 0) + (sources?.web_sources?.length || 0);
      const recentRuns = (status.history || []).slice(0, 6);

      // Redraw only when something shown actually changed (router.changed).
      if (!changed("overview", [stats, days[13], reviews.total, verification, sourceCount,
        running?.source || null, lastRun ? [lastRun.source, lastRun.status] : null, !!status.gpu_locked,
        recentRuns.map((r) => [r.source, r.status, r.ended_at || r.started_at])])) return;

      el.innerHTML = "";

      // KPI row
      const kpis = document.createElement("div");
      kpis.className = "kpis";
      kpis.append(
        kpiTile({ label: "Total startups", value: fmt.num(stats.total), accent: true, route: "#/browse" }),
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

      // Paid search credits — fetched once on open (above), so a provider
      // being unreachable can never break the rest of the overview.
      el.appendChild(creditsCard);
      el.appendChild(cloudCard);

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
