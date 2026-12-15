# Review Inbox agent — ChatGPT researches each question and settles it itself

*Written 15 Dec 2026, for the owner.*

Each phase stands on its own and can be handed over separately. Read "Context" and "Rules" first; every phase depends on them.

## Context

The owner wants the Review Inbox emptied by ChatGPT, not by people. On 15 Dec 2026 the inbox held **555 open questions** after the full check (`processing/full_check.py`).

### Why ChatGPT doesn't clear them today

These numbers were measured on the live inbox on 15 Dec 2026.

ChatGPT already has a verdict on almost every one. Two things stop it acting.

**A. The owner's earlier rules forbid the action.**

| Stuck because | Open |
|---|---|
| Duplicate: "same company, sure", but no shared website or founder on record | 64 |
| Duplicate: "same company, sure", but the websites differ | 16 |
| "Is this a startup?": a person's name, no company known | 86 |
| "Is this a startup?": the real name is known, but a rename is never automatic | 39 |

**B. ChatGPT only reads what is stored, and never goes and looks.**

| Stuck because | Open |
|---|---|
| Field question: "neither value fits" (90 of the startups have NO website) | 113 |
| Field question: keep the stored value? Unsure | 22 |
| Duplicate: "same company", but only medium or low confidence | 44 |
| Duplicate: "not enough information" | 43 |
| "Is this a startup?": organisation, event, fund or description, at medium or low confidence | about 100 |

A person would search the web for these. Today ChatGPT can't. The one exception is `processing/review_researcher.py`, which runs a few free searches per question and applies a value only from the startup's own site.

**Inflow:** about 17 new questions a day (6 duplicates, 4 field questions, 7 startup checks).

### The decision that changes the rules (owner, 15 Dec 2026)

| Question | Owner's answer |
|---|---|
| **Merges** | Allowed when the agent is sure **and** found a web page proving they are one company: the official site, Impressum, a register entry, or a press release naming both. Unproven pairs still go to the owner. |
| **Name and website** | May be set by the agent when found on the company's **own official site** (or its Impressum). Each change is shown in History and can be undone with one click. |
| **People's names stored as startups** | The agent searches for that person's startup. If it finds it, it **renames** the record. If it finds nothing, it moves the record to **Kept out** (restorable). Nothing comes back to the owner. |
| **Still unsure after research** | It stays in the inbox with everything the agent found and its best guess, ready for one click. |

### What exists and is reused

- **The single route to the cloud:** `reasoning/cloud_llm.py` (`chat_json`, `prepare`, `_record`, budget, cooldown).
  - Contact placeholders, people pseudonymised, partner guard, cost log in `cloud_llm_calls`.
  - **Every agent call must go through this file.** The contract test `tests/test_cloud_llm.py` forbids cloud calls anywhere else.
- **Web search:** `ingestion/web_search.search(query, providers=FREE_PROVIDERS)` (SearXNG, free). The paid chain is capped by `settings.resolver_max_paid_searches`.
- **Page fetch:** `processing/review_researcher._own_site_pages` / `ingestion` page fetch (`page_fetch.fetch` returns `{"snippet": ...}`). trafilatura is used for the text.
- **Official-site check:** `processing/web_verifier._is_official_website`.
- **Same site:** `processing/auto_merge.site_key` and `real_domain`.
- **Reversible actions, each with an audit trail:**
  - **Merge:** `processing/field_merge.merge_records` writes a `MergeSnapshot` first; Undo is under Recent merges. The wrapper is `auto_merge.merge_one`.
  - **Set a field:** `_apply_field_updates` / `review_resolver.settle_field_keep` / `review_researcher._apply_sourced`. Each change is logged in `FieldChange` (History), and Undo is per change.
  - **Not a startup:** `processing/legitimacy.move_out`, which goes to Kept out (`rejected_candidates`) and can be restored.
  - **Close with "keep stored":** `review_actions.reject_review` writes a `SuppressedMatch`.
- **Machine-closure markers:** closures carry `evidence.outcome` / `by="resolver"`, so they never count as a human decision in the trust ledger (`processing/trust.py`, `DecisionAudit`).
- **Jobs:**
  - kinds in `processing/jobs.KINDS` + `worker/handlers.HANDLERS`, with `jobs.set_progress`;
  - the "Clear up with ChatGPT" button is `processing/review_cleanup.py`, served by `/reviews/cleanup` and `ui/static/js/views/reviews.js`.
- **Tool calling: tested on 15 Dec 2026.**
  - The company key does function calling through **`/v1/responses`**.
  - `/v1/chat/completions` refuses tools when reasoning is on: "use /v1/responses or set reasoning_effort to 'none'".
  - Sol called the tool correctly and used the result in its next turn.

## Rules for every phase

1. **One route to the cloud.** The agent's model calls go through `cloud_llm`, using a new `chat_tools()` beside `chat_json`. It applies the same four steps (partner guard, contact placeholders, pseudonymisation, redaction) to **every message, tool results included**, and is logged in `cloud_llm_calls`. Send with `store: false` and the full message list each turn. Do **not** rely on `previous_response_id`, which needs server-side storage.
2. **The model decides; Python acts.** The model never writes to the database. It calls a final `decide(...)` tool with an action from a fixed list, and Python checks that action against the policy table (Phase A3) before doing anything.
3. **Every action is reversible and attributed.** Use only the paths listed above, mark each one `by="inbox agent"`, and store the evidence trail in `review.evidence["agent"]`.
4. **Proof means a URL the agent actually fetched,** quoted in its decision. Python re-checks that the URL is in that run's fetch log (`processing/regional_enrich` was caught with invented citation URLs in Aug 2026, memory "regional-enrich-identity-match-bug"). It also checks that the quoted words appear on that page (fold-matched).
5. **Budget.**
   - Per question: at most 8 model turns, 4 searches and 5 page fetches.
   - Per run: a dollar cap, `agent_run_usd`, default $15.
   - The monthly `cloud_llm_monthly_usd` (60) budget still applies: downgrade to Luna at 80%, pause at 100%.
6. **Never:**
   - use paid search beyond the existing cap;
   - fetch login-only pages;
   - send pasted partner text (Ask HubDrive use cases never reach the agent);
   - change a record a person protected: restored, confirmed, marked interested, or in a use case (see `full_check._protected_ids`).
7. **Tests never reach the cloud or the live worker.** `conftest` already blanks the cloud settings; use fakes for search and fetch.

---

## Phase A1 — The agent's door: `cloud_llm.chat_tools`

**Goal:** one function that runs a tool-calling conversation through the Responses API, with the same privacy steps and cost log as `chat_json`.

**`reasoning/cloud_llm.py`:**
- `chat_tools(task, system, user, tools, run_tool, *, max_turns=8, max_tokens=3000, ref=None, known_names=(), keep=()) -> dict`
  - `tools` is a list of Responses-API function definitions (`{"type":"function","name","description","parameters","strict":true}`), passed through `strictify()`.
  - `run_tool(name, args) -> str` is supplied by the caller. Every returned string goes through the **same mapping** as the first message (contacts → placeholders, names → `[PERSON_n]`). Placeholders in the model's tool arguments are **restored** before `run_tool` sees them.
  - **The loop:**
    1. POST `{root}/responses` with `{"model", "input": messages, "tools", "store": false, "max_output_tokens"}`.
    2. For each `function_call` in `output`, run the tool and append `{"type":"function_call_output","call_id","output"}`, together with the model's own output items.
    3. Repeat until the model calls `decide`, or `max_turns` is reached.
  - **Returns:** `{"decision": <decide args, unmasked>, "turns": n, "tool_log": [...], "model": ...}`.
- **Cost:** `_record` is called once per HTTP call, using `usage.input_tokens/output_tokens/cached_tokens`.
- `root` is `cloud_llm_base_url` with any `/chat/completions` stripped.
- **New task:** `"inbox_agent": ("Review Inbox agent: research and settle a question", False)` in `TASKS`, smart tier.

**Tests, in `tests/test_cloud_llm.py`, with a fake `_post`:**
- A founder name in a tool result never reaches the fake.
- A placeholder in tool arguments is restored before `run_tool`.
- `max_turns` stops the loop.
- Partner terms in a tool result stop the run, record `partner_term`, and send nothing further.
- `store` is false in every body.

## Phase A2 — Tools the agent may use (`processing/inbox_agent/tools.py`)

All tools are local Python, read-only, and return short text (≤2,500 characters each).

| Tool | Does | Reuses |
|---|---|---|
| `get_record(id)` | The stored record: name, website, city, country, founded, staff, industry, founders, description, source excerpt, source URL | `Startup` |
| `search_web(query)` | Top 8 results: title, URL, snippet. Free providers first; the paid chain only within `resolver_max_paid_searches` | `web_search.search` |
| `fetch_page(url)` | The page's main text, cut to 2,500 characters. Adds it to the run's **fetch log** (URL → text) | page fetch + trafilatura |
| `find_impressum(website)` | Fetches `/impressum`, `/imprint`, `/legal`, `/kontakt` on that site and returns the first that has a company name and address | as `contact_finder` |
| `similar_records(id)` | Up to 5 stored records with the same site, same name, or a close embedding | `full_check.candidate_pairs` logic |
| `decide(action, ...)` | The final answer. The schema depends on the question type (Phase A3) | — |

Every tool call is logged into `review.evidence["agent"]["steps"]` as `{tool, args, url?, chars}`; page text is not stored.

**Tests:** each tool with fakes; `fetch_page` refuses non-http(s) URLs and login walls (HTTP 401/403); the fetch log holds exactly the fetched URLs.

## Phase A3 — The agent and its policy (`processing/inbox_agent/agent.py`)

`settle(db, review) -> str` runs one question:
1. Build the goal text for the question type.
2. Call `cloud_llm.chat_tools(...)`.
3. **Check the decision against the policy below.**
4. Act through the existing reversible path, or leave the question open with the findings.

It returns `"done"`, `"left"` or `"failed"`.

### Allowed decisions per question type

**Duplicate (`possible_duplicate`):**

| `decide` action | Python does it only if |
|---|---|
| `merge(keeper_id, proof_url, proof_quote)` | confidence high; `proof_url` is in the fetch log; the quote is on that page; the page is official (one of the companies' own sites, an Impressum, a register) or it names both records. Keeper: the record the check trusts more (as `full_check` does). Through `auto_merge.merge_one` → snapshot + Undo |
| `different(proof_url?, reason)` | confidence high → `reject_review` (writes a `SuppressedMatch`) |
| `unsure(best_guess, findings)` | always → stays open; findings saved for the owner |

**Field question (`field_update`):**

| `decide` action | Python does it only if |
|---|---|
| `set(field, value, proof_url, proof_quote)` | high confidence; the proof page is on the startup's **own site** (`site_key` matches the stored or the newly found website) or is its Impressum; the quote contains the value. Through `_apply_sourced` (History, Undo) |
| `keep_stored(reason)` | high confidence → `settle_field_keep` |
| `unsure(...)` | stays open |

**Name and website (owner, 15 Dec 2026):** `set(field="website" | "name")` is allowed under the same own-site proof. For a website, the fetched page must be official (`_is_official_website`) and must name the company. A website found for a startup that had none also counts as a fill.

**"Is this a startup?" (`legitimacy_check`):**

| `decide` action | Python does it only if |
|---|---|
| `confirm(proof_url, proof_quote)` | high confidence; own official site found and fetched; the page names the record's name |
| `rename(new_name, website?, proof_url, proof_quote)` | high confidence; the proof page names the new company **and** ties it to the record (the person as founder, or the description); the new name is not already a stored record (if it is → `merge` with that record instead, same proof). Through a logged field change (History, Undo) |
| `not_a_startup(kind, reason)` | high confidence → `legitimacy.move_out` (Kept out, restorable) |
| `person_no_company(searches)` | the record's name is a person; at least 2 searches done; no company found → `move_out` (owner, 15 Dec 2026: "else Kept out") |
| `unsure(...)` | stays open |

**Anomaly:** left alone in this plan.

**Protected records:** for a protected record, any action other than `unsure` / `keep_stored` / `confirm` is turned into `unsure` with the note "a person stood up for this record".

**What the owner sees on a question left open:** `llm_explanation` = the best guess + 2–3 findings, each with its URL; `evidence["agent"]` = the full step log.

**Tests** (fake `chat_tools`, real database rows with the PYTEST prefix):
- each allowed action is carried out;
- each forbidden case becomes `unsure`: low confidence, a proof URL not fetched, a quote missing from the page, a merge proved by a third-party page that names only one of the two, a protected record;
- a person with no company found → Kept out;
- a rename to an existing record → merge, not a second record.

## Phase A4 — Running it

- **`processing/inbox_agent/run.py`:** `async run(progress, *, apply: bool, limit: int, types=None, usd_cap=15) -> dict`.
  - It goes through the open questions, oldest first, 6 side by side (`cloud_llm.map_ordered`).
  - It stops at the dollar cap, or when the monthly budget pauses.
  - Each finished question writes its result at once, so a crash loses nothing.
- **Report mode first** (`apply=False`): the same research, but `decide` is only recorded in `reports/inbox_agent/<stamp>.jsonl`, and nothing changes.
- **Job kind `inbox_agent`** with params `{apply, limit}` + handler.
- **The existing "Clear up with ChatGPT" button** (`review_cleanup.run`) gets a 7th step: the agent, with `apply=True` and the run cap, for every question still open after steps 1–6.
- **Nightly**, after the resolver: the agent on new questions only (cap $1/night).
- **Re-asking:** a question the agent left open is not researched again for 14 days, unless its records changed.

## Phase A5 — Seeing and trusting what it did

- **Review Inbox card "What ChatGPT did":**
  - last run: settled / merged / renamed / moved out / left for you, and its cost;
  - a list of the last 200 agent actions, each with the proof link and an **Undo** (reusing merge Undo, `FieldChange` revert, and Kept-out restore).
- **Spot check:** each morning the digest lists 5 random agent actions from the night with their proof links.
- **Self-stop:** if people undo more than 10% of the last 50 agent actions of one kind (merge, rename, set, move out), that kind switches to `unsure` until the owner turns it back on. This is shown on the card.
- **Trust ledger:** agent actions are machine closures and never count as human decisions; human undos count against the agent.

## Rollout and gates

| Step | Gate to go on |
|---|---|
| A1–A3 built, suite green | — |
| Report run on 60 questions (20 of each type) | The owner reads the 60 decisions and proof links. Zero wrong merges and zero wrong renames; no more than 3 wrong overall. |
| Apply on those 60 | Spot-check 10 records live (values and History), not only the counts |
| Apply on the rest (about 495) | Watch the undo rate for a week |
| Nightly on | — |

## Cost (measured prices, Sol: $2 in / $10 out per 1M tokens)

- **Per question:** about 6 turns, about 15,000 input tokens and 2,000 output tokens, so about **$0.03–0.05**.
- **The 555 open now:** about **$17–28** once. This month's spend is $8.19, against a $60 budget.
- **Ongoing:** about 17 new questions a day → about **$15 a month**. Searches are free (SearXNG); paid searches stay within the existing cap.

## Expected result

From the measured breakdown, if the agent finds proof for about two in three of the stuck questions:
- the inbox falls from 555 to **about 80–120**;
- after that it stays near **10–20**, each left with its findings for one click.

The rest are real conflicts, or startups with almost no trace on the web.

## Files

**New:**
- `processing/inbox_agent/__init__.py`, `tools.py`, `agent.py`, `run.py`
- `tests/test_inbox_agent.py`

**Changed:**
- `reasoning/cloud_llm.py` (`chat_tools`, task `inbox_agent`)
- `processing/review_cleanup.py` (step 7)
- `processing/jobs.py`, `worker/handlers.py`, `worker/schedule.py`
- `api/routes/reviews.py` (agent actions list + undo, card data)
- `ui/static/js/views/reviews.js` + `i18n/de.js`
- `processing/digest.py` (spot check)
- `config/__init__.py` (`agent_run_usd`, `agent_nightly_usd`, `agent_max_turns`, `agent_undo_stop_rate`)
- `tests/test_cloud_llm.py`
