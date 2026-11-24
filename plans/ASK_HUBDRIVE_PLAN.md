# Ask HubDrive — paste a use case, search our database first, then the web (privacy-safe), and work it like a CRM

> Approved 17 Nov 2026, not started. Copied from the Claude plan file so it lives next to its mockups in `plans/ask_hubdrive_mockups/`.

## Context

Last week a partner request (DACHSER, "sustainable construction") was answered entirely by hand:
1. Read the email and split it into three areas.
2. Search HubDrive and the web.
3. Apply the DACH-only and "not too old" rules.
4. Write a USP line per startup and pick a Top 3.
5. Find contact emails from imprint pages.
6. Write the outreach email.

The owner wants HubDrive to do this:
- **Ask with a prompt.** Paste a full email or use case, or type a short prompt.
- **Database first.** HubDrive breaks the text down and searches its own database by meaning and labels, and shows which stored startups fit each area best.
- **Web second.** Only if too little is found does it search the web.
- **Privacy.** All of this stays within data protection (Datenschutz).
- **CRM.** Work each use case like a CRM: shortlist, contacted, replied, presented to the partner.

**Owner decisions (17 Nov 2026):**
- **Web search:** free first (local SearXNG). Paid services (Exa, Tavily, Serper, all US-based) only on an explicit click, after the exact queries are shown.
- **Users:** colleagues will use HubDrive soon. So every saved item records who made it, and access control is part of the plan.
- **In scope:** the use-case board with CRM stages, the contact finder with outreach drafts, and the alive and news watch. Pipedrive is not in scope.

**What already exists and gets reused:**

*Database search*
- **Thesis ranking:** `processing/thesis_matcher.rank` already ranks startups by semantic closeness (the stored Qdrant vectors) plus industry, tech-cluster and keyword boosts. A use-case "area" is the same thing as an ad-hoc thesis.
- **Taxonomy:** `config/thesis_loader.get_taxonomy()` gives the valid industries and tech clusters.
- **Region buckets:** `processing/scope.py` holds the DACH and EU country sets.
- **Filtered list:** `/scout/list` (`api/routes/scout.py:688-974`) already builds every SQL filter and already ranks by thesis.
- **Vectors:** `qdrant_store.get_vectors` and `search_startups`.

*Web search*
- **Free-only mode exists:** `ingestion/web_search.search(..., providers=FREE_PROVIDERS)` already supports it (`web_search.py:352-373`), and `processing/legitimacy.py` already uses it.
- **Credit display:** `processing/search_credits.py` and `/usage/credits` show how much paid credit is left.

*Background work and the LLM*
- **Job queue:** `processing/jobs.KINDS` + `worker/handlers.py` + `jobs.set_progress`. All long work runs in the worker; the API only queues (contract test).
- **GPU lock:** `processing/gpu_lock` is FIFO and shared through Postgres.
- **Local LLM:** schema-constrained calls in `reasoning/qwen_client.py`. The 14B model (`qwen3:14b`) handles judgement, the 7B model handles extraction.

*Startup checks and adding*
- **Is-it-a-startup check:** `processing/legitimacy.assess`.
- **Already-in-HubDrive matching:** the matcher in `processing/matcher.py`.
- **Adding a startup:** `POST /scout/add-startup`, which goes through `upsert_startup`.

*Existing flags*
- `Startup.tags` (ARRAY), `interest_status`, `founded_year`, `verification_status`.

**Privacy facts found while planning:**
- **Any website can read HubDrive.** `api/main.py:56-62` sets `CORSMiddleware(allow_origins=["*"], allow_credentials=True)` and there is no auth, so any web page open in a browser on the Mac can read the localhost API.
- **Searches are logged.** `logs/api.log` stores every keyword search verbatim (`GET /scout/list?q=…`, 411 lines today).
- **Query text on errors.** `web_search.py:377-383` logs query text when a provider fails.

---

## Mockups (reference screens, made 18 Nov 2026 for the team meeting)

**Where they are:**
- In the repo: `plans/ask_hubdrive_mockups/`.
- The editable source page that renders them is `mockups_source.html` in the same folder. It uses the dashboard's real colours (`ui/static/css/theme.css`: lime `#D3E85B` on the dark theme) and the logo `ui/static/assets/logo-lime.png`.
- Copies: Desktop `HubDrive_Future_Features/` (images, a zip, and the meeting deck `HubDrive_Future_Features.pptx`).

**Status:** these are **targets for look and wording, not specs**. Where a mockup and this plan disagree, the plan wins. All startup data on them is example data. The startup-watch names are made up.

| Image | Shows | Phase |
|---|---|---|
| `01_How_it_works.png` | The five-step flow: paste, understand, our DB first, web only if needed, shortlist/contact | Overview U1–U4 |
| `02_Ask_HubDrive.png` | Paste box, the breakdown as editable "need" cards, rule chips (DACH only), "Search our startups", earlier requests | U1 (breakdown + chips) |
| `03_Best_matches.png` | Results in a column per need, Strong/Partial/Weak fit badges, the quoted "Why", "Look further on the web" when strong fits < 3 | U1 (judge_fit) → U2 trigger |
| `04_Web_search_privacy_check.png` | The exact queries before sending, blocked ones struck through with a reason, free vs paid buttons, search log | U2 (query_guard + preview + audit) |
| `05_Use_case_board.png` | Kanban by stage, a tab per partner, Top 3 pins, next-step date, "new since yesterday" from the standing search, history timeline | U3 |
| `06_Contacts_and_email.png` | Contact emails with source page, "none published, never guessed", DE/EN draft, "name the partner" off by default, copy + mark contacted | U4 |
| `07_Startup_watch.png` | Counts (watched / working / gone / news), a status row per startup, news chips, the Monday digest line | U5 |
| `08_Data_protection.png` | What stays inside and what may go out; the 90-day deletion of pasted text | U0 + shared rules |

**UI wording to keep** (it was shown to colleagues):
- "Ask HubDrive" and "Use cases" as the nav labels.
- "Strong fit" / "Partial fit" / "Weak fit".
- "Look further on the web".
- "Search (free)" and "Deeper paid search · asks first".
- "Blocked · names the partner" and "Blocked · a person's name".
- "None published", and "never guessed" as the note under it.
- "HubDrive only writes the draft. You send it yourself."

**Two things the mockups add that the phases above don't spell out yet:**
- **Weak fits:** the results show a collapsed "+ N more · Weak fit" row, so nothing is silently hidden. Add `weak` to the U1 `fit` enum, or show the leftover candidates ranked below `partial`.
- **Earlier requests:** the Ask screen shows a strip of earlier requests with their counts. This comes from the `use_cases` list endpoint and needs no new data.

---

## Shared rules for every phase

1. **What may leave the Mac:** only the web-search queries that HubDrive wrote and the person clicked. It never sends:
   - the pasted text;
   - the partner's name;
   - people's names, email addresses or phone numbers;
   - anything read from the database.
2. **Model:** all LLM work stays on the local Ollama. No cloud model.
3. **Never automatic:**
   - Nothing is added to the startups table without a click.
   - No email is ever sent by HubDrive; it only drafts.
   - The name and website of a startup are never auto-resolved.
4. **Free first, paid on click.** Paid search is a separate button that shows the exact queries and the remaining credit.
5. **Ownership:** every saved use case, candidate change and contact note records `created_by` / `changed_by`. Until the entrance/SSO exists this is `"owner"`.
6. **Long work** (anything with an LLM loop or web calls) is a job kind in the worker, never inside the API.

---

## Phase U0 — Privacy groundwork (small, do first)

- **`api/main.py`:** replace `allow_origins=["*"]` with the dashboard's own origins (`http://127.0.0.1:8000`, `http://localhost:8000`) from a setting `cors_origins`, and set `allow_credentials=False`.
- **Log redaction:** add a `logging.Filter` on the `uvicorn.access` logger that replaces query-string values with `…`. Example: `/scout/list?q=…&country=…` (in `api/main.py` or a small `api/log_privacy.py`).
- **`ingestion/web_search.py:377-383`:** log the provider and error only, not the query.
- **Settings** (`config/__init__.py`):
  - `usecase_raw_text_days = 90`: the pasted text is deleted after this; the breakdown and results stay.
  - `cors_origins`.
- **Team access:** HubDrive must not be opened on the network until the planned entrance/SSO exists. When it lands, the user name it provides fills `created_by`. A homemade login is not part of this plan.

**Verify:**
- A test that a request from `Origin: https://evil.example` gets no CORS allow header.
- A test that the access-log filter turns `?q=dachser` into `?q=…`.

## Phase U1 — Ask HubDrive: break down → database search → fit check

**New `processing/use_case.py`, three steps.**

**1. `breakdown(text) -> dict`.** One 14B call with a JSON schema, new method `qwen_client.breakdown_use_case`. It returns:
- **`areas`:** one to five items, each with:
  - `title` and `summary` (the summary is what gets embedded);
  - `keywords` and `exclude_keywords`;
  - `industries` and `tech_clusters`.
- **`criteria`:** `countries` (DACH when the text or the owner rule says so), `founded_after`, `funding_stages`, `max_employees`.
- **`private_terms`:** the partner's name, people's names, emails and phone numbers found in the text. These are used only to block them from web queries (U2), and are never shown in results.

Validation: industries and tech clusters not in `get_taxonomy()` are dropped. Countries are mapped through `scope.py`.

A short prompt ("fintech seed Munich") gives one area plus criteria. Use the existing schema rules: every key required, enums only, no nullable.

**2. `search_db(area, criteria) -> list`.** No LLM, fast.
- **Shared filter builder:** move the SQL filter building out of `/scout/list` into a shared helper, `api/routes/scout.py` → `processing/startup_query.py::build_query(filters)`, used by both. It keeps the visibility filter and excluded-entity handling.
- **Ranking:** refactor `thesis_matcher.rank(thesis_id, …)` into `rank_against(thesis_dict, …)`. `rank` becomes a two-line wrapper, so existing behaviour is unchanged.
- **Semantic extras:** add Qdrant `search_startups` hits that pass the same filters (they are "related" ones the tags missed).
- Keep the top 20 per area.

**3. `judge_fit(area, candidates)`.** 14B, batches of 5 startups per call, new method `qwen_client.judge_fit_batch`.
- **Output per startup:** `fit` (`strong` | `partial` | `no`), a one-sentence `reason` and a `usp_line`.
- **Grounding:** the reason must quote a phrase that appears in the stored description (fold-matched, the same check as the extraction grounding). If it doesn't, the fit is downgraded to `partial` with the note "not supported by the stored text".
- **Missing data:** startups without a description are listed separately as "could not be judged — no description" rather than silently dropped.

**Jobs:**
- **Job kind `use_case_analyse`:** runs steps 2 and 3 for all areas, with progress per area. Roughly 3 areas × 4 calls × ~6 s ≈ 1–2 minutes.
- **Breakdown:** step 1 runs first as its own short job kind, `use_case_breakdown`. The person sees the areas and criteria as editable chips and clicks "Search our database". That way the plan is visible before the work starts.

**Storage** (new tables in `database/models.py` + `scripts/migrate_use_cases.py`, idempotent `create_all`):

| Table | Holds |
|---|---|
| `use_cases` | `id`, `title`, `partner` (internal only), `raw_text` (deleted after 90 days), `breakdown` (JSON), `status` (`open` \| `closed`), `created_by`, `created_at` |
| `use_case_candidates` | `use_case_id`, `area`, `startup_id` (null for web finds), `web_name`, `web_url`, `fit`, `reason`, `usp_line`, `score`, `stage`, `contact_email`, `note`, `changed_by`, `updated_at` |
| `candidate_events` | Every stage change or note, with who and when: the CRM timeline |

**API** (new `api/routes/usecases.py`): create from text, edit breakdown, start analyse, get results, list, delete (hard delete, including raw text).

**UI:** a new view, `ui/static/js/views/usecases.js` ("Ask HubDrive"):
- A large text box ("Paste the email or describe the use case").
- The breakdown as chips.
- Results grouped by area. Each startup shows a fit badge, reason, USP line and its tags, and opens the existing startup drawer.

**Done when** the DACHSER email, pasted as is, finds most of the 17 startups already picked by hand (tags "Top-Match CO2-Bau" and "Nachhaltiges Bauen Nov 2026") with no non-DACH result. See Verification.

## Phase U2 — Web search when the database has too little (privacy-guarded)

- **Trigger:** an area with fewer than 3 `strong` fits shows "Search the web for this area". It is never automatic.
- **Queries:** `qwen_client.write_search_queries(area)` writes 3–5 queries from the area's **summary and keywords only**. It never sees the raw text or the private terms.
- **New `processing/query_guard.py::check(query, private_terms) -> (ok, reasons)`.** Deterministic rules:
  - block email and phone patterns;
  - block any private term (fold-matched);
  - block any `Founder` name in the database;
  - block URLs;
  - block a query longer than 12 words.

  Blocked queries are shown struck through with the reason. They are never sent.
- **Preview:** the person sees the exact queries and the service: "SearXNG (local, forwards to Bing/DuckDuckGo without account or cookies)". Then they click **Search**.
  - Paid is a second button: "Also search with paid services (US)". It is shown with the remaining credit from `search_credits`, and it uses the same, already-shown queries.
- **Job kind `use_case_web`:**
  1. `web_search.search(q, providers=FREE_PROVIDERS)`, or the full chain only when the paid button was clicked.
  2. Fetch the top result pages locally (`trafilatura`; the headless fetch from `ingestion/web_scraper` for JS-only sites).
  3. Extract startups with the existing 7B `extract_startups`.
  4. `legitimacy.assess`.
  5. Apply the criteria (DACH, founded after).
  6. Run the matcher against the database. "Already in HubDrive" links to the record; new ones become candidates with `startup_id = null` and their source link.
- **Add:** an "Add to HubDrive" button per web candidate calls the existing add-startup path, with the use case's tag. It is never automatic.
- **Audit:** every sent query is recorded in `candidate_events` (query, service, who, when), so it is always clear what left the Mac.

## Phase U3 — Use-case board (CRM)

- **Stages per candidate:** `found` → `shortlisted` → `contacted` → `replied` → `meeting` → `presented to partner` → `won` / `declined`. They change by drag or a dropdown, and each change writes a `candidate_events` row.
- **Board view:** a tab in `usecases.js` with columns per stage, a filter by area, "Top 3" pins, and per-candidate notes and next-step date.
- **Startup drawer:** a new "Use cases" section lists every use case the startup is in, with stage and last contact. This is the global CRM history ("contacted for DACHSER on 16 Nov").
- **Shortlisting:** it adds the tag `UC: <title>` to the startup, which replaces the hand-made tags like "Top-Match CO2-Bau". Removing it from the shortlist removes the tag.
- **Exports:**
  - the list as "Name / website | USP line" (the format the colleague asked for);
  - CSV;
  - the existing one-pager batch (`onepager_batch` job) for the shortlisted ones.
- **Standing search:** while a use case is `open`, the nightly worker ranks the day's new startups against its areas (U1 step 2 only, no LLM). It adds any above the threshold as `found`, with a "new since yesterday" badge. One line in the existing daily digest.

## Phase U4 — Contact finder + outreach drafts

- **New `processing/contact_finder.py::find(website) -> {email, source_url}`.**
  - **Pages:** fetch `/impressum`, `/imprint`, `/kontakt`, `/contact`, `/legal`, the homepage and the footer, plus the headless fetch for JS-only sites.
  - **Extraction:** plain addresses, `mailto:` links and Cloudflare `data-cfemail` (decode).
  - **Choice:** keep **role addresses only**, such as info@, contact@, hello@, office@, kontakt@ or sales@, that are on the startup's own domain. Personal-looking addresses (first.last@) are never stored automatically.
  - **Never guessed.** If nothing is published, record "none published" with the pages checked.
- **New startup columns:** `contact_email`, `contact_source_url`, `contact_checked_at` (migration). The drawer shows the email with its source link and a **Remove** button (the right to erasure).
- **Job kind `contact_find`:** runs for a use case's shortlisted startups, or for selected ones from Browse.
- **Outreach draft:** a template per language (DE/EN), editable per use case. It contains the three areas, the request (deck plus a 30-minute call) and the sender signature.
  - **Hook line:** one sentence per startup from the 14B model, written only from the stored description and grounded like the U1 reasons.
  - **Partner toggle:** "Name the partner" is **off by default** ("a partner from the logistics sector").
  - **Output:** copy-to-clipboard and a `mailto:` link. HubDrive never sends.
  - Copying marks the candidate `contacted` after a confirm.

## Phase U5 — Alive + news watch

- **Job kind `site_watch`, weekly**, for every startup in an open use case, plus anyone marked interested:
  - fetch the website;
  - store `website_status` (`ok` | `redirect` | `dead`) and `website_checked_at` (migration);
  - mark `dead` only after two failing weeks, because one failure can be a blip.
- **News:** one free-only query per watched startup (company name + "Finanzierung OR Insolvenz OR funding"), capped at 50 per week. Hits whose page mentions the company name are shown as news chips in the drawer and on the board. Company names are not personal data. Founder names are never used.
- **Digest:** one digest line: "2 shortlisted websites went dead, 3 news items".

---

## Files

**New:**
- `processing/use_case.py`
- `processing/query_guard.py`
- `processing/startup_query.py`
- `processing/contact_finder.py`
- `processing/site_watch.py`
- `api/routes/usecases.py`
- `ui/static/js/views/usecases.js`
- `scripts/migrate_use_cases.py`
- Tests: `test_use_case.py`, `test_query_guard.py`, `test_contact_finder.py` (saved HTML fixtures incl. a Cloudflare-encoded address), `test_privacy_cors_logs.py`, `test_site_watch.py`

**Modified:**
- `processing/thesis_matcher.py`: `rank_against`.
- `api/routes/scout.py`: use `startup_query.build_query`.
- `reasoning/qwen_client.py`: `breakdown_use_case`, `judge_fit_batch`, `write_search_queries`, `outreach_hook`.
- `processing/jobs.py` KINDS + `worker/handlers.py`: `use_case_breakdown`, `use_case_analyse`, `use_case_web`, `contact_find`, `site_watch`.
- `worker/schedule.py`: standing search nightly, `site_watch` weekly.
- `database/models.py`: three tables + five startup columns.
- `api/main.py`: CORS, router, log filter.
- `ingestion/web_search.py`: no query text in logs.
- `config/__init__.py`.
- `ui/static/js/app.js`, `router.js`, `api.js` (new view), plus the drawer section in `browse.js`.
- `processing/digest.py`: two lines.

## Verification

1. **The real case as the benchmark.** Paste the DACHSER email unchanged into Ask HubDrive.
   - The breakdown should give the three areas, with criteria DACH.
   - U1 should find at least 12 of the 17 hand-picked startups (the two tags above) as `strong` or `partial`, with zero non-DACH results.
   - Every `strong` reason should quote stored text.
   - Run the same test with a short prompt ("CO₂-armer Beton Startups Schweiz").
2. **Privacy:**
   - `test_query_guard`: queries containing "DACHSER", a founder's name, an email or a phone number are blocked.
   - A test that `use_case_analyse` never calls `web_search` (mock asserts zero calls).
   - A test that `use_case_web` without the paid flag passes `providers=FREE_PROVIDERS`.
   - The CORS and log-redaction tests from U0.
   - After a live run, check that `logs/api.log` has no query text and that `logs/search_usage.json` shows no Exa/Serper spend.
3. **Contact finder:** fixtures from last week's real pages give info@kahnttietze.de, contact@fenx.ch and info@contex-mesh.com. Ferrum gives "none published". A first.last@ address is not stored.
4. **CRM:**
   - A stage change writes an event with `changed_by`.
   - Shortlisting adds the `UC:` tag and un-shortlisting removes it.
   - The standing search adds a new matching startup on the next nightly run.
5. **Worker contract:** the existing test banning background tasks under `api/` stays green, and all new work runs as job kinds.
6. **Full suite:** `python3 -m pytest -q` and `tests/test_dashboard_smoke.py` green. Also a manual pass in the dashboard: paste → chips → results → web preview → board → copy outreach.

## Order

U0 → U1 (benchmark with the owner) → U2 → U3 → U4 → U5. Each phase is self-contained for a hand-off.

## Later ideas (not in this plan)

- **Pipedrive (read-only):** mark startups already known, so shortlists skip them.
- **Partner page:** a one-page summary per use case (areas, Top 3 with reasons, one-pager links) to share with the partner.
- **"Similar to this startup" button** in the drawer: the same U1 search, seeded from one startup's vector.
- **Profile health:** a Browse filter for "can't be found by Ask" (no description or no vector), so the gaps get filled first.
