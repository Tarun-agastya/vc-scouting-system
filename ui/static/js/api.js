/* ══════════════════════════════════════════════════════════════════════════
   SCOUT — API client
   Thin wrapper over the existing FastAPI endpoints. The dashboard is served
   BY that same API (/dashboard), so requests are same-origin: no CORS, no
   base URL config, no auth headers: the sign-in is an HttpOnly cookie the
   browser sends by itself; a 401 sends the person to signin.html.
   ══════════════════════════════════════════════════════════════════════════ */

import { locale } from "./i18n.js";

const BASE = ""; // same origin

/** Drop null/undefined/empty/"(all)" so we never send noise filters. */
function qs(params = {}) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v === null || v === undefined || v === "" || v === "(all)") continue;
    p.append(k, v);
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

/* Not signed in, or the sign-in ended (sign-out, reset, removed from the
   People list, settings.session_days passed): to the sign-in page, and back
   to this page afterwards. */
let leaving = false;
function toSignIn() {
  if (leaving) return;
  leaving = true;
  location.replace(`signin.html?next=${encodeURIComponent(location.hash || "#/overview")}`);
}

async function request(method, path, { body, timeout = 30000, reason } = {}) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeout);
  const headers = {};
  if (body) headers["Content-Type"] = "application/json";
  // Every delete carries the reason the person gave (router.askReason); the
  // API refuses a delete without one. URL-encoded: a header can't carry umlauts.
  if (reason) headers["X-Delete-Reason"] = encodeURIComponent(reason);
  try {
    const res = await fetch(`${BASE}${path}`, {
      method,
      signal: ctrl.signal,
      headers,
      body: body ? JSON.stringify(body) : undefined,
    });
    if (res.status === 401) toSignIn();
    if (!res.ok) {
      // FastAPI puts the reason in {detail: ...}
      let detail = `${res.status} ${res.statusText}`;
      try {
        const j = await res.json();
        if (j.detail) detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
      } catch { /* non-JSON error body */ }
      throw new Error(detail);
    }
    return res.status === 204 ? null : res.json();
  } catch (err) {
    if (err.name === "AbortError") throw new Error("Request timed out — is the API running?");
    if (err instanceof TypeError) throw new Error("Cannot reach the backend. Is the API running?");
    throw err;
  } finally {
    clearTimeout(t);
  }
}

const get = (p, params) => request("GET", p + qs(params));
const post = (p, body, opts = {}) => request("POST", p, { body, ...opts });
const patch = (p, body) => request("PATCH", p, { body });
const put = (p, body) => request("PUT", p, { body });
const del = (p, params, reason) => request("DELETE", p + qs(params), { reason });

/* multipart/form-data POST for the one-pager uploads — bypasses the JSON
   request() helper. Drafting runs locally and can take minutes while an
   ingestion run holds the GPU, hence the long ceiling. */
function appendCommon(form, { draftLang, webSearch, paidSearch }) {
  form.append("draft_lang", draftLang);
  form.append("web_search", webSearch ? "true" : "false");
  form.append("paid_search", paidSearch ? "true" : "false");
}

async function postForm(path, form) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), 620000);
  try {
    const res = await fetch(path, { method: "POST", body: form, signal: ctrl.signal });
    if (res.status === 401) toSignIn();
    if (!res.ok) {
      let detail = `${res.status} ${res.statusText}`;
      try {
        const j = await res.json();
        if (j.detail) detail = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail);
      } catch { /* non-JSON error body */ }
      throw new Error(detail);
    }
    return res.json();
  } catch (err) {
    if (err.name === "AbortError") throw new Error("Generation timed out — is the local model busy with an ingestion run?");
    throw err;
  } finally {
    clearTimeout(t);
  }
}

export const api = {
  health: () => get("/health"),
  whoami: () => get("/whoami"),
  signOut: () => post("/auth/signout"),
  // People list (admins; api/routes/auth.py)
  people: () => get("/auth/people"),
  addPerson: (email, name, role) => post("/auth/people", { email, name, role }),
  setRole: (id, role) => patch(`/auth/people/${encodeURIComponent(id)}`, { role }),
  resetPerson: (id) => post(`/auth/people/${encodeURIComponent(id)}/reset`),
  unlockPerson: (id) => post(`/auth/people/${encodeURIComponent(id)}/unlock`),
  removePerson: (id, reason) => del(`/auth/people/${encodeURIComponent(id)}`, undefined, reason),
  // Trash and Activity (24 Nov 2026)
  listTrash: (status = "trashed") => get("/trash", { status }),
  restoreTrash: (id) => post(`/trash/${id}/restore`),
  purgeTrash: (id) => del(`/trash/${id}`),
  emptyTrash: () => post("/trash/empty"),
  activity: (params) => get("/activity", params),
  activityUnseen: () => get("/activity/unseen"),
  activitySeen: () => post("/activity/seen"),
  activityRequests: (params) => get("/activity/requests", params),
  // Ask HubDrive (processing/use_case.py)
  useCases: () => get("/usecases"),
  useCase: (id) => get(`/usecases/${id}`),
  createUseCase: (body) => post("/usecases", body),
  editUseCase: (id, body) => patch(`/usecases/${id}`, body),
  rereadUseCase: (id) => post(`/usecases/${id}/reread`),
  searchUseCase: (id) => post(`/usecases/${id}/search`),
  stopUseCase: (id) => post(`/usecases/${id}/stop`),
  deleteUseCase: (id, reason) => del(`/usecases/${id}`, null, reason),
  // U2 web search, U3 board, U4 contacts and drafts
  planWeb: (id, n) => post(`/usecases/${id}/web/${n}/plan`),
  editWebQueries: (id, n, queries) => put(`/usecases/${id}/web/${n}/queries`, { queries }),
  searchWeb: (id, n, paid = false) => post(`/usecases/${id}/web/${n}/search`, { paid }),
  addWebFind: (id, cid) => post(`/usecases/${id}/candidates/${cid}/add`),
  editCandidate: (id, cid, body) => patch(`/usecases/${id}/candidates/${cid}`, body),
  useCaseEvents: (id) => get(`/usecases/${id}/events`),
  useCaseCsvUrl: (id) => `${BASE}/usecases/${id}/export.csv`,
  findContacts: (id, candidateIds = null) => post(`/usecases/${id}/contacts`, { candidate_ids: candidateIds }),
  outreachDraft: (id, cid, lang, namePartner) =>
    get(`/usecases/${id}/candidates/${cid}/draft`, { lang, name_partner: namePartner }),
  saveOutreach: (id, templates) => put(`/usecases/${id}/outreach`, { templates }),
  startupUseCases: (sid) => get(`/usecases/startups/${sid}`),
  setContact: (sid, email) => put(`/usecases/startups/${sid}/contact`, { email }),
  removeContact: (sid, reason) => del(`/usecases/startups/${sid}/contact`, null, reason),

  // ── Startups ──────────────────────────────────────────────────────────
  listStartups: (filters) => get("/scout/list", filters),
  overviewStats: () => get("/scout/overview-stats"),
  getStartup: (id) => get(`/scout/startup/${id}`),
  /** Countries present in the DB with counts, plus DACH and "no country" — powers Browse's country filter. */
  listCountries: () => get("/scout/countries"),
  /** Distinct source websites actually present in the DB, with counts — powers the Browse source filter. */
  listSourceSites: () => get("/scout/source-sites"),
  editStartup: (id, changes) => patch(`/scout/startup/${id}`, changes),
  /** Phase Q3: bulk Interested/Not Interested marking. status: "interested" | "not_interested" | null (clears back to unset). */
  markInterest: (ids, status) => post("/scout/mark-interest", { ids, status }),
  /** block=true: also stop it being ingested again ("not a startup"). */
  /** Name type-ahead (⌘K palette) — keyword only, a few ms per keystroke. */
  /** Paid web-search credits left (Tavily, Exa, Serper) — cached 60 s server-side. */
  searchCredits: (refresh = false) => get("/usage/credits", refresh ? { refresh: true } : {}),
  /** The company GPT (cloud model): on/off per task, this month's use, caps — never what was sent. */
  cloudLlm: () => get("/usage/cloud-llm"),
  suggestStartups: (q, limit = 6) => get("/scout/suggest", { q, limit }),
  bulkDeleteStartups: (ids, block = false, reason) => post("/scout/startups/bulk-delete", { ids, block }, { timeout: 120000, reason }),
  deleteStartup: (id, block = false, reason) => del(`/scout/startup/${id}`, { confirm: "true", block: block ? "true" : "false" }, reason),
  /** Review Inbox: delete the startup a grouped entry is about (and block it by default). */
  deleteGroupedStartup: (masterId, block = true, reason) =>
    post(`/reviews/grouped/${encodeURIComponent(masterId)}/delete?block=${block}`, null, { reason }),
  listExcluded: () => get("/scout/excluded"),
  allowExcluded: (id, reason) => del(`/scout/excluded/${encodeURIComponent(id)}`, undefined, reason),
  /* Phase 2: what CHANGED about a record, as opposed to source_history's
     record of where it was seen. */
  startupHistory: (id, limit = 60) => get(`/scout/startup/${id}/history`, { limit }),
  /**
   * Semantic (vector) search — different endpoint + shape from listStartups.
   * Its synthesis step queues on the SAME gpu_mutex as ingestion (see
   * /scout/search's own docstring) — if a scrape/sweep is mid-run, this
   * waits behind the whole thing, not just a moment. Found live 14 Aug 2026:
   * the default 30s client timeout meant search reliably errored out
   * whenever ingestion happened to be running, even though the request was
   * queued fine server-side and would have succeeded. Extended to match the
   * timeout already used for /startup/{id}/web-verify and /compare — the
   * other two endpoints that queue on this same mutex for a single LLM call.
   *
   * Two-phase as of 16 Sep 2026. The extended timeout above stopped search
   * from ERRORING mid-ingestion, but it could not stop it from BLOCKING:
   * the whole result list waited on the report, so a search during a sweep
   * showed a spinner for minutes and read as broken even though it was
   * working. Pass `synthesize: false` for matches only — no Ollama call, no
   * mutex, ~60ms — which is what Browse now does first. `searchTimeout`
   * shortens the client timeout for that fast call so it cannot inherit the
   * 320s budget meant for the LLM half.
   */
  semanticSearch: (query, opts = {}) => {
    const { searchTimeout, ...body } = opts;
    return post("/scout/search", { query, limit: opts.limit ?? 30, ...body },
                { timeout: searchTimeout ?? 320000 });
  },
  /**
   * Phase P-3: on-demand web verification for ONE startup. Runs a live
   * search + a 14B verdict call (100-300s observed) — extended timeout,
   * well past the 30s default. Returns proposed changes for an inline
   * confirm; never writes anything itself (see api.editStartup to apply).
   */
  // Queues the check in the worker and returns at once; poll webVerifyStatus.
  webVerifyStartup: (id) => post(`/scout/startup/${id}/web-verify`),
  webVerifyStatus: (id) => get(`/scout/startup/${id}/web-verify`),
  /** Phase P-4: similar-startup table + AI "which is stronger to suggest" verdict. Same extended timeout as web-verify — one LLM call, 100-300s. */
  compareStartup: (id, limit = 5) => post(`/scout/startup/${id}/compare?limit=${limit}`, null, { timeout: 320000 }),

  // ── Reviews ───────────────────────────────────────────────────────────
  listReviews: (filters) => get("/reviews", filters),
  getReview: (id) => get(`/reviews/${id}`),
  /** Phase Y (5 Aug): the Review Inbox collapsed to one entry per startup. */
  listReviewsGrouped: (filters) => get("/reviews/grouped", filters),
  resolveGroupedReviews: (masterId, selections) =>
    post(`/reviews/grouped/${masterId}/resolve`, { selections }),
  /**
   * Settle ONE field and leave the rest of a startup's reviews pending.
   * `value` applies that candidate; `reject:true` keeps the current value
   * and suppresses every candidate for that field. A review only closes
   * once every field it proposed has been decided.
   */
  resolveSingleField: (masterId, field, { value = null, reject = false } = {}) =>
    post(`/reviews/grouped/${masterId}/field/${encodeURIComponent(field)}/resolve`,
         { value, reject }),
  /** That field's own past, for the per-field history toggle. */
  fieldHistory: (startupId, field, limit = 12) =>
    get(`/scout/startup/${startupId}/history`, { field, limit }),
  approveReview: (id) => post(`/reviews/${id}/approve`),
  rejectReview: (id) => post(`/reviews/${id}/reject`),
  renameAndKeep: (id, name) => post(`/reviews/${id}/rename`, { name }),
  listRejectedCandidates: (filters) => get("/reviews/rejected-candidates", filters),
  rejectedCandidatesBulk: (action, ids, reason) => post("/reviews/rejected-candidates/bulk", { action, ids }, { timeout: 180000, reason }),
  /** Reverses an approved possible_duplicate/anomaly merge — reinserts the deleted row, leaves the master untouched. */
  undoMerge: (id) => post(`/reviews/${id}/undo-merge`),

  /* Field-level merge (Phase 3). The preview marks which fields actually
     differ so the screen can collapse the ones both records agree on — on a
     real pair that is usually most of them. */
  mergePreview: (id) => get(`/reviews/${id}/merge-preview`),
  mergeReview: (id, choices) => post(`/reviews/${id}/merge`, { choices }),
  recentMerges: (limit = 30) => get("/reviews/merges/recent", { limit }),
  undoFieldMerge: (snapshotId) => post(`/reviews/merges/${snapshotId}/undo`),
  /** Phase Q4: approve/reject a human-selected set of reviews in one call — still 100% human-triggered, just fewer clicks. */
  bulkApproveReviews: (ids) => post("/reviews/bulk-approve", { ids }),
  bulkRejectReviews: (ids) => post("/reviews/bulk-reject", { ids }),
  /** Possible duplicates, one entry per company with every copy (27 Oct 2026). */
  listDuplicateGroups: (filters) => get("/reviews/duplicate-groups", filters),
  duplicateGroupPreview: (groupId) => get(`/reviews/duplicate-groups/${groupId}/preview`),
  /** picks {field: [recordId…]}, separate [recordId…], delete [recordId…] */
  mergeDuplicateGroup: (groupId, body, reason) =>
    post(`/reviews/duplicate-groups/${groupId}/merge`, body, { timeout: 120000, reason }),
  /** The inbox bulk toolbar: action approve|reject|delete on rows of any kind. */
  bulkInboxEntries: (action, entries, reason) =>
    post("/reviews/entries/bulk", { action, entries }, { timeout: 300000, reason }),
  /** target: "incoming" | "master" | "both" — neither merge nor keep, just remove the data */
  deleteReview: (id, target, block = false, reason) => post(`/reviews/${id}/delete?target=${target}&block=${block}`, null, { reason }),
  /** Exact SQL-aggregated risk-level breakdown (Phase Z-4) — never disagrees
   *  with the Pending KPI tile the way a capped client-side sample could. */
  reviewCounts: (status = "pending") => get("/reviews/counts", { status }),
  /** Phase 4 (autonomy plan): the nightly resolver's last run, for the
   *  Review Inbox's "last night" card. Empty object if it has never run
   *  (resolver_enabled is off, or scripts/resolve_reviews.py hasn't been
   *  used yet). */
  resolverLastRun: () => get("/reviews/resolver/last-run"),
  /** A4: per-field human-agreement ledger and what it currently earns. */
  autonomy: () => get("/reviews/autonomy"),
  /** "Clear up with ChatGPT" (15 Dec 2026): the last run, its progress, and whether it can run now. */
  reviewCleanup: () => get("/reviews/cleanup"),
  startReviewCleanup: () => post("/reviews/cleanup"),
  fullCheck: () => get("/reviews/full-check"),
  startFullCheck: (apply = false) => post("/reviews/full-check", { apply }),
  agentActions: (kind = "") => get("/reviews/agent", kind ? { kind } : {}),
  undoAgentAction: (id) => post(`/reviews/agent/${id}/undo`),
  resumeAgentKind: (kind) => post("/reviews/agent/resume", { kind }),
  /**
   * Phase Z-4 (12 Aug): act on EVERY review matching a filter, not just a
   * loaded page — the queue-clearing endpoints. Both re-embed/re-score per
   * row they touch, so give them real headroom past the 30s default; always
   * call with dry_run:true first (the default) to get a real count for a
   * confirm dialog before ever passing dry_run:false.
   */
  bulkResolveFiltered: (filters, action, dryRun = true) =>
    post("/reviews/bulk-resolve-filtered", { ...filters, action, dry_run: dryRun }, { timeout: 120000 }),
  bulkResolveGrouped: (filters, dryRun = true) =>
    post("/reviews/grouped/bulk-resolve", { ...filters, dry_run: dryRun }, { timeout: 120000 }),

  // ── Regional register (Phase RC) ──────────────────────────────────────
  /** Established local employers tracked for membership outreach. A separate
   *  dataset from startups — deliberately never mixed into Browse/search. */
  listRegional: (filters) => get("/regional", filters),
  regionalStats: () => get("/regional/stats"),
  regionalFacets: () => get("/regional/facets"),
  /** Background enrichment progress — inferred from the data, so it is
   *  accurate whoever started the run. */
  regionalEnrichmentStatus: () => get("/regional/enrichment-status"),
  getRegional: (id) => get(`/regional/${id}`),
  /** Only the CRM columns are writable; machine-gathered fields carry
   *  citations and are owned by the enrichment pipeline. */
  editRegional: (id, changes) => patch(`/regional/${id}`, changes),
  /** Server-side CSV of the CURRENT filter set (not just the loaded page),
   *  semicolon-delimited + BOM so German Excel opens it with umlauts intact. */
  regionalExportUrl: (filters) => `/regional/export.csv${qs(filters)}`,
  regionalExportSelectedUrl: (ids) => `/regional/export.csv?ids=${ids.map(encodeURIComponent).join(",")}`,
  regionalBulkEdit: (ids, changes) => post("/regional/bulk-edit", { ids, changes }),
  regionalBulkDelete: (ids, reason) => post("/regional/bulk-delete", { ids }, { reason }),

  // ── One-pager generator ───────────────────────────────────────────────
  /** Drafts on disk, one entry per startup with its "de" and "en" versions. */
  listOnePagers: () => get("/onepager"),
  getOnePagerYaml: (slug, lang = "de") => get(`/onepager/${encodeURIComponent(slug)}/yaml?lang=${lang}`),
  /** Rendered preview + editable PowerPoint are plain URLs (iframe / download).
   *  German is the final, exported version, hence the default. */
  onePagerPreviewUrl: (slug, lang = "de") => `/onepager/${encodeURIComponent(slug)}/preview?lang=${lang}`,
  onePagerPptxUrl: (slug, lang = "de", draft = false) =>
    `/onepager/${encodeURIComponent(slug)}/pptx?lang=${lang}${draft ? "&draft=true" : ""}`,
  /** (Re)create one language version from the other with the local model. */
  translateOnePager: (slug, fromLang, force = false) =>
    post(`/onepager/${encodeURIComponent(slug)}/translate?from_lang=${fromLang}&force=${force}`, null,
         { timeout: 620000 }),
  /**
   * Upload a pitch deck and generate a draft. multipart/form-data, so this
   * bypasses the JSON `request()` helper. The server runs the generator as a
   * subprocess (see api/routes/onepager.py) — a local 7B draft over a dense
   * deck takes ~20-60s, and longer if an ingestion run is holding the GPU,
   * so this gets the same generous ceiling as the other LLM-bound calls.
   */
  onePagerDisk: (slug) => get(`/onepager/${encodeURIComponent(slug)}/disk`),
  deleteOnePager: (slug, reason) => del(`/onepager/${encodeURIComponent(slug)}`, undefined, reason),
  /** F6: settle a fact ({field, value}) or confirm the facts ({confirm: true}), no redraft. */
  editOnePagerFacts: (slug, body) => post(`/onepager/${encodeURIComponent(slug)}/facts`, body),
  /** One-pagers from the HubDrive database: a background batch, one startup at a time. */
  onePagerBatch: () => get("/onepager/batch"),
  createOnePagersFromDb: (body) => post("/onepager/from-database", body),
  /** Tavily balance, pipeline reserve and the one-pager's own monthly search use. */
  onePagerSearchBudget: () => get("/onepager/search-budget"),
  /**
   * Upload a pitch deck and generate a draft (both languages). Your own input
   * — location, founded, teamSize, notes (facts + instructions), logo file —
   * beats every other source; empty fields keep earlier input on an overwrite.
   */
  generateOnePager({ file, name, url, noLlm, force, draftLang = "de", webSearch = true,
                     paidSearch = true, location, founded, teamSize, notes, logo, sensitive }) {
    const form = new FormData();
    if (file) form.append("deck", file);
    if (sensitive) form.append("sensitive", sensitive);
    form.append("name", name);
    if (url) form.append("url", url);
    form.append("no_llm", noLlm ? "true" : "false");
    form.append("force", force ? "true" : "false");
    appendCommon(form, { draftLang, webSearch, paidSearch });
    for (const [k, v] of [["location", location], ["founded", founded],
                          ["team_size", teamSize], ["notes", notes]]) {
      if (v) form.append(k, v);
    }
    if (logo) form.append("logo", logo);
    return postForm("/onepager/generate", form);
  },
  /**
   * Redraft from the kept deck with the input panel exactly as shown — here an
   * empty field CLEARS that input (the panel is prefilled with what was given).
   */
  regenerateOnePager(slug, { url, draftLang = "de", webSearch = true, paidSearch = true,
                             location = "", founded = "", teamSize = "", notes = "", logo, sensitive }) {
    const form = new FormData();
    if (url) form.append("url", url);
    if (sensitive) form.append("sensitive", sensitive);
    appendCommon(form, { draftLang, webSearch, paidSearch });
    form.append("location", location);
    form.append("founded", founded);
    form.append("team_size", teamSize);
    form.append("notes", notes);
    if (logo) form.append("logo", logo);
    return postForm(`/onepager/${encodeURIComponent(slug)}/regenerate`, form);
  },

  // ── Sources ───────────────────────────────────────────────────────────
  listSources: () => get("/sources"),
  addWebSource: (src) => post("/sources/web", src),
  addRssFeed: (feed) => post("/sources/rss", feed),
  deleteWebSource: (id, reason) => del(`/sources/web/${id}`, undefined, reason),
  deleteRssFeed: (url, reason) => del(`/sources/rss?url=${encodeURIComponent(url)}`, undefined, reason),

  // ── Site profiles (Phase R-2 — adaptive pipeline) ───────────────────────
  /** What the structural inspector has learned about each source's page shape. */
  listSiteProfiles: () => get("/sources/profiles"),
  /** Force a fresh probe now, bypassing the cache. Pass {source_id} or {url}. */
  reinspectSource: (target) => post("/sources/profiles/reinspect", target, { timeout: 60000 }),
  pinSiteProfile: (id) => post(`/sources/profiles/${id}/pin`),
  unpinSiteProfile: (id) => post(`/sources/profiles/${id}/unpin`),
  /** "Profile all sources" — fire-and-forget; poll batchProfileStatus. */
  batchProfileSources: () => post("/sources/profiles/batch"),
  batchProfileStatus: () => get("/sources/profiles/batch-status"),

  // ── Ingestion ─────────────────────────────────────────────────────────
  ingestionStatus: (runId) => get("/ingestion/status", runId ? { run_id: runId } : {}),
  runAll: () => post("/ingestion/run-all"),
  runRss: () => post("/ingestion/rss", { max_entries: 50 }),
  /** days: search window — omit for the routine 14-day top-up, or pass e.g. 3650 for a full backfill. */
  runNewsletters: (days) => post(`/ingestion/newsletters${days ? `?days=${days}` : ""}`),
  runAccelerators: () => post("/ingestion/scrape-accelerators"),
  runUniversities: () => post("/ingestion/scrape-universities"),
  /** Targeted single-source run -> {status, run_id} */
  runTargeted: (target) => post("/ingestion/targeted", target),
  /** Cancel the currently-running ingestion (or a specific run_id). */
  stopIngestion: (runId) => post(`/ingestion/stop${runId ? `?run_id=${runId}` : ""}`),

  // ── Verification (Phase H-3 / Phase W) ───────────────────────────────
  verificationStatus: () => get("/verification/status"),
  runRecheck: (limit = 20) => post(`/verification/recheck?limit=${limit}`),
  runWebVerify: (limit = 15) => post(`/verification/web-verify?limit=${limit}`),
  /** Phase Q2: run recheck/web-verify on an explicit human-selected set of startups from Browse (fire-and-forget; find the run via /ingestion/status). */
  /**
   * The Deduplicate button. ids=null runs on every record, an array on the
   * duplicates OF those records. Always call with dryRun:true first (the
   * default) and show the counts before ever passing dryRun:false — an apply
   * merges records and takes a backup, so give it real headroom.
   */
  dedupRun: (ids, { dryRun = true, includeReview = true, limit = 300 } = {}) =>
    post("/dedup/run", { ids, dry_run: dryRun, include_review: includeReview, limit }, { timeout: 900000 }),
  recheckSelected: (ids) => post("/verification/recheck-selected", { ids }),
  webVerifySelected: (ids) => post("/verification/web-verify-selected", { ids }),

  // ── Classification (Phase V-2) ────────────────────────────────────────
  classificationStatus: () => get("/classification/status"),
  runReclassify: (limit = 20) => post(`/classification/reclassify?limit=${limit}`),

  // ── Theses (Phase V-3 / V-4) ──────────────────────────────────────────
  listTheses: () => get("/theses"),
  thesesTaxonomy: () => get("/theses/taxonomy"),
  addThesis: (thesis) => post("/theses", thesis),
  deleteThesis: (id, reason) => del(`/theses/${id}`, undefined, reason),
};

/* ── Formatting helpers (shared by all views) ─────────────────────────── */

export const fmt = {
  /** "2026-07-17T13:04:22" -> "17 Jul, 13:04" */
  dateTime(v) {
    if (!v) return "—";
    const d = new Date(v.endsWith?.("Z") ? v : v + "Z");
    if (isNaN(d)) return "—";
    return d.toLocaleString(locale, {
      day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
    });
  },
  date(v) {
    if (!v) return "—";
    const d = new Date(v.endsWith?.("Z") ? v : v + "Z");
    return isNaN(d) ? "—" : d.toLocaleDateString(locale, { day: "numeric", month: "short", year: "numeric" });
  },
  /** Seconds since an ISO timestamp -> "1m 12s" (for live elapsed). */
  elapsed(since) {
    if (!since) return "—";
    const start = new Date(since.endsWith?.("Z") ? since : since + "Z");
    const s = Math.max(0, Math.floor((Date.now() - start.getTime()) / 1000));
    return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
  },
  num: (n) => (n === null || n === undefined ? "—" : Number(n).toLocaleString(locale)),
  text: (v, fallback = "—") => (v === null || v === undefined || v === "" ? fallback : String(v)),
};

/** Escape untrusted strings before injecting into innerHTML. Optional fallback
 *  text (itself escaped) is used when v is null/undefined/empty string. */
export function esc(v, fallback = "") {
  const s = (v === null || v === undefined || v === "") ? fallback : String(v);
  return s
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}
