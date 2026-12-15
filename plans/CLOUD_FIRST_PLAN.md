# HubDrive cloud-first — every AI job on the company GPT, within $60 a month

> Owner decisions, 15 Dec 2026. Each phase below stands on its own: read its
> "Read first" files, do its tasks, check its "Done when". Shared rules first.

## Context

**Starting point.**
- **On the company GPT:** only the one-pager is live there, through its own door `templates/one_pager/cloud.py`.
- **Wired, but switched off:** the other 13 public jobs are wired to `reasoning/cloud_llm.py`. They still run on the Mac's local Ollama models (qwen 7B/14B, gemma4), and the embeddings are local `nomic-embed-text`.
- **Benchmark of 8 Dec** (`validation/cloud_bench/`): the company GPT is 3–8× faster. It is equal or better on extraction, "is it a startup?" and Ask HubDrive; worse on duplicate decisions with Luna.

**Goal.** Every AI job runs on the company GPT, so HubDrive no longer needs the Mac and can be hosted on an ordinary server (hosting is a separate plan, after this one). The code is also changed to suit GPT models, instead of carrying the workarounds that small local models needed.

**Owner decisions (15 Dec 2026):**
- **Models**
  - The **fast tier is Luna**, for volume work (extraction, labelling, classification).
  - The **smart tier is Sol**, for judgement work (Ask HubDrive, duplicates, "is it a startup?", reviews, one-pagers).
  - Both come from `.env`, so Terra can replace either later without code changes.
- **Budget:** $60 a month for the company GPT. Hosting is paid separately.
- **At the budget limits**
  - **80%:** smart jobs move to the fast tier, and the owner gets an email.
  - **100%:** background jobs (crawling, rechecks, explanations) pause until the 1st. Jobs a person starts (Ask HubDrive, one-pagers) keep working on the fast tier. The owner gets an email.
- **Sensitive inputs, with no local model left:** they are stripped on the server and then sent.
  - **Partner emails:** the partner's name, other company names, people's names, emails and phone numbers become placeholders before sending, and are put back afterwards.
  - **Pitch decks:** people and companies are found by rules plus the spaCy name recogniser. The "what else to remove" box takes the exact words or numbers to remove.
- **Embeddings:** OpenAI's (`text-embedding-3-small`, 1536 dimensions). Every startup is re-embedded once.

**Prices** (third-party reports, Dec 2026; check OpenAI's own price page before relying on them).

| Model | Input $/1M tokens | Output $/1M tokens | Cached input $/1M tokens | Batch |
|---|---|---|---|---|
| Luna | 0.10 | 0.50 | 0.01 | ½ |
| Terra | 1 | 5 | 0.05 | ½ |
| Sol | 2 | 10 | 0.10 | ½ |

**Monthly estimate, from the volumes measured on 8 Dec:**

| Work | Calls a month | Cost a month |
|---|---|---|
| Extraction (fast tier) | ~16,300 | $4–7 |
| Judgement jobs (smart tier) | ~2,500 | $15–20 |
| One-pagers (smart tier) | ~30 | ~$2 |
| Embeddings | — | under $1 |
| **Total** | | **about $25–30**, half the budget |

The rest of the budget is headroom for Sol's reasoning tokens and for re-crawl months.

## Rules for every phase

1. **One way out.** Every call goes through `reasoning/cloud_llm.py`, or through `templates/one_pager/cloud.py` for the isolated one-pager tool. The contract tests in `tests/test_cloud_llm.py` and `tests/test_cloud_routing.py` stay green.
2. **What never leaves the server as it is.**
   - A partner's name or a use case's private terms. They are refused, or replaced by placeholders where this plan says so.
   - People's names: replaced by placeholders.
   - Emails, phone numbers and street addresses: cut.
   - Deck parts the uploader marked.
   - Deck pictures with text, figures or people.
3. **The answer is still checked locally,** as today: grounding against the source text, the cluster-in-industry check, the cited-URL guard, and the figure check. A cloud answer is never trusted more than a local one was.
4. **Money is measured, not guessed.**
   - Every call records its tokens, including cached input, and its cost in dollars.
   - The month's spend decides the tier and the pause.
   - A spend that can't be read counts as "over", so nothing is spent.
5. **No silent fallback once the local model is gone.** In `llm_mode=cloud`:
   - a failed call is retried with a backoff, then the job fails visibly;
   - the dashboard and the digest show it;
   - it never quietly writes a worse answer.
6. **Tests never reach the real service.** The `conftest.py` blanking stays, and new tests use fakes.

---

## Phase G0 — Tiers, money and GPT-shaped calls  *(foundation)*  *(built 15 Dec 2026)*

**Read first:**
- `reasoning/cloud_llm.py`
- `config/__init__.py` (`cloud_llm_*`)
- `processing/digest.py`
- `templates/one_pager/cloud.py`
- `database/models.py::CloudLLMCall`

**Tasks**
1. **Tiers.**
   - New settings: `cloud_llm_model_fast` (default `gpt-6-luna`) and `cloud_llm_model_smart` (default `gpt-6.1-sol`).
   - `TASKS` gains a tier per task. Fast: `extract_startups`, `label_entities`, `classify_startup`, `site_strategy`. Smart: everything else.
   - `chat_json` picks the model from the tier and the budget level.
2. **Prices and cost.**
   - A `cloud_llm_prices` setting (a JSON string in `.env`, with the table above as the default).
   - New `CloudLLMCall` columns `model`, `tokens_cached` and `cost_usd`, through `_LATE_COLUMNS`.
   - Cost per call = (input − cached) × input price + cached × cached price + output × output price. Reasoning tokens are part of output.
3. **Budget levels.**
   - `budget_level()` returns `ok`, `downgrade` (≥80%) or `pause` (≥100%) of `cloud_llm_monthly_usd` (default 60).
   - Spend is the month's `sum(cost_usd)` plus the one-pager log's costs.
   - **downgrade:** the smart tier uses the fast model.
   - **pause:** calls from `actor == automatic` (background) raise `CloudUnavailable("budget_paused")`. Interactive calls run on the fast tier.
   - The state is written to `logs/cloud_budget.json` for the isolated one-pager door, which reads it.
   - The old `cloud_llm_daily_calls` and `cloud_llm_monthly_chars` caps are replaced.
4. **Emails at 80% and 100%.** Sent once per month per threshold, through the existing digest mailer (`processing/digest.py`'s sender). The digest line shows dollars spent and the level.
5. **Strict structured outputs.**
   - `_strictify(schema)` adds `additionalProperties: false` at every object level and makes every key required, then sends `strict: true`.
   - Schemas with enums keep them.
   - The local-model schema rules (no nullable, no anyOf) already fit.
6. **Cache-friendly message layout.**
   - Fixed instructions and rules go in the **system** message.
   - Only the variable text (the page, the record) goes in the user message, at the end.
   - Cache hits come back in `usage.prompt_tokens_details.cached_tokens`.
7. **Card and digest.** The Company GPT card shows the dollars this month against $60, the level, and the model per tier.

**Do not:**
- raise the budget in code;
- let an unreadable spend allow spending;
- send `temperature` (Sol and Luna refuse it).

**Done when:**
- Unit tests prove the tier choice, the cost formula (with cached tokens), each budget level's behaviour and that the emails fire once.
- The strictified schemas accept the real answers (a recorded fake per job).
- A ping with Sol and with Luna is logged with its cost.

## Phase G1 — Cloud-only mode: no Ollama, no GPU lock  *(built 15 Dec 2026; not switched on)*

**Read first:**
- `reasoning/qwen_client.py` (`_cloud_first`, `routed_json`)
- `processing/gpu_lock.py` (`gpu_for`)
- `processing/scout_controller.py` (`_execute`, `_preflight`)
- `ingestion/web_scraper.py` (`num_workers`)
- `worker/handlers.py`

**Tasks**
1. **Setting `llm_mode`:** `local`, `hybrid` (today's default) or `cloud`.
   - **cloud:** every public task counts as listed, and `routed()` is true for all of them while the budget allows. The local path is never called. After 3 attempts with backoff (2 s, 8 s, 30 s), `QwenClient._cloud_first` raises instead of returning None.
   - **hybrid:** stays as today.
2. **Preflight.** It checks the company GPT (a models-list call), not Ollama, when `llm_mode=cloud`.
3. **GPU lock.** In cloud mode `gpu_for()` and `scout_controller.gpu_mutex` take nothing. There is no GPU to protect, and sweeps can run alongside Ask HubDrive.
4. **Parallel work.** Extraction runs `cloud_llm_concurrency` (default 8) at once in crawls, newsletters and RSS, through the existing `map_ordered` and the crawler's workers.
5. **The one-pager tool:**
   - In cloud mode `templates/one_pager/llm.py::_chat` never falls back to Ollama; it reports the failure.
   - `llm.find_names` and `llm.find_passages` are replaced in Phase G3.

**Do not:**
- remove the local code paths (hybrid stays possible on the Mac);
- start any model process on the server.

**Done when:**
- With `llm_mode=cloud` and Ollama stopped, a test sweep and an Ask search work.
- A fake outage fails the job visibly after the retries.
- `test_cloud_routing.py` runs in all three modes.

## Phase G2 — Fit the jobs to GPT models  *(built 15 Dec 2026)*

**Read first:**
- `reasoning/prompts.py`
- `ingestion/chunker.py` (`CHUNK_SIZE=1800`)
- `ingestion/worker_queue.py` (`names_per_chunk`)
- `reasoning/qwen_client.py::extract_startups` (separate `label_entities` call)
- `config/tuning.yaml`
- `processing/legitimacy.py`

**Tasks**
1. **Bigger pieces.** In cloud mode, `CHUNK_SIZE` and `names_per_chunk` come from settings: `cloud_chunk_chars=12000` and `cloud_names_per_chunk=60`.
   - Whole pages and newsletters are read in one piece: fewer calls, and every company is read with its own context.
   - This also addresses the cross-attribution bug, where facts slid onto a neighbouring company because the 7B saw half a page.
2. **One extraction call instead of two.** In cloud mode the extraction schema also returns `entity_type` and `name_is_stated` per company, and the separate `label_entities` call is skipped. `legitimacy.assess` reads the same `_entity` fields.
3. **Prompts written for GPT.** New cloud variants sit next to the local ones (`EXTRACTION_PROMPT_GPT` and the like); the local ones stay for hybrid.
   - Short, plain rules.
   - No ALL-CAPS warnings or repeated examples that existed only for 7B models.
   - The include/exclude rules from `tuning.yaml` are quoted once.
   - Rules first, in the system message, so they are cached; the page goes last.
   - **Owner question kept open:** the exclude list drops medtech, biotech and e-commerce. The benchmark showed GPT follows it, the 7B didn't. Decide whether that is wanted.
4. **Duplicate decisions on Sol.** The duplicate prompt gets the same fields plus the website and its domain, and a clear rule: "same company only when name AND website/domain or founders agree". Luna was too unsure there (11 of 30 unsure). Re-measured in G6.
5. **Unchanged:** grounding, the figure check, the URL guard and the cluster check. They stay as the safety net.

**Do not:**
- delete the local prompts;
- loosen grounding "because GPT is better".

**Done when:**
- `scripts/bench_cloud_task.py` (G6) shows extraction recall on real excerpts at least as good as 8 Dec, junk at 0, and fewer calls per crawled page.
- The unit tests for the new schema fields pass.

## Phase G3 — Sensitive inputs without a local model  *(built 15 Dec 2026)*

**Read first:**
- `processing/use_case.py::breakdown`
- `reasoning/qwen_client.py::breakdown_use_case`
- `reasoning/pseudonymize.py`
- `reasoning/cloud_llm.py` (`TASKS` with `breakdown_use_case` private, `prepare`)
- `templates/one_pager/sanitize.py`
- `templates/one_pager/llm.py` (`find_names`, `find_passages`)
- `ui/static/js/views/onepager.js` (`sensitiveHTML`)

**Tasks**
1. **Partner emails** (`breakdown_use_case` becomes "stripped").
   - **New `reasoning/strip_private.py`:** `strip(text, partner=None) -> (text, mapping)` and `restore(obj, mapping)`.
   - **What it replaces:**
     - the `partner` field and its variants → `[PARTNER]`;
     - company names in email domains (`@dachser.com` → DACHSER) → `[PARTNER]`;
     - spaCy ORG spans and legal-form matches (GmbH, AG…) → `[COMPANY_n]`;
     - people (spaCy PER plus the role and title rules in `pseudonymize.py`) → `[PERSON_n]`;
     - emails, phones and addresses → cut.
   - **How it's sent:** `cloud_llm` gets a stripped-task path. The partner guard is skipped for this one task, because the partner name was already replaced; everything else applies. The answer is restored, so `private_terms` hold the real names, which the web-search guard needs.
   - **Refusal:** if a known partner name or any private term of open use cases is still found after stripping, the call is refused.
2. **Decks without a local model.**
   - `sanitize.Redactor.learn` uses the rules plus spaCy for people and companies when `find_names` is unavailable, which is already its fallback. It is tightened: acronyms of 5 capitals or fewer and common nouns are not companies.
   - The "what else" box becomes **"exact words or numbers to remove, one per line"**. They are matched literally, case-insensitive.
   - The UI text, the German strings and `_sensitive_flag` change accordingly.
3. **Task flags in `cloud_llm.TASKS`:** `breakdown_use_case` becomes public-after-stripping. `outreach` stays private (it uses no model).

**Do not:**
- send a partner email that still contains the partner's name;
- drop the "nobody answered" rule for decks.

**Done when:**
- The tests use the real DACHSER request text from the DB. The sent text has no "DACHSER", no person and no email, and the restored breakdown has the private terms back.
- The deck tests from 9 Dec pass with spaCy-only finding, and the typed-words removal works.

## Phase G4 — Deck pictures checked anywhere  *(built 15 Dec 2026; Linux engine verified only with stand-ins)*

**Read first:**
- `templates/one_pager/sanitize.py::screen_deck_images`
- `templates/one_pager/tools/imagecheck.swift`

**Tasks**
1. The checker has two engines:
   - **On macOS,** Apple Vision (as today).
   - **Elsewhere,** Tesseract OCR (`pytesseract`) for words and digits, plus OpenCV's face detector (`opencv-python-headless`, Haar cascade) for people.
2. Rules unchanged: 0 words, 0 digits, no faces, no logo walls.
3. With no engine, no deck picture is shown, as today.

**Done when:**
- On this Mac both engines agree on the 80 deck pictures used on 9 Dec. Faces and the logo wall are caught.
- `requirements.txt` and the hosting notes list `tesseract-ocr`.

## Phase G5 — OpenAI embeddings

> **Blocked (15 Dec 2026).** The key answers `403 model_not_found` for `text-embedding-3-small` and `-large`, and its model list has none: only gpt-6-luna, gpt-6.1-sol, gpt-6.1-terra, transcribe and realtime. **Ask IT to enable an embedding model for this project.**
>
> Until then, embeddings stay on `nomic-embed-text` via Ollama. That model is small and runs on a server CPU, so hosting is not blocked; it just keeps one small model process on the server.

**Read first:**
- `embeddings/embedder.py` (the single entry point `embedder.embed`)
- `vector_db/qdrant_store.py` (`VECTOR_DIM=768`, collection `startups`)
- `processing/matcher.py` (similarity thresholds)
- `processing/startup_search.py`
- `processing/thesis_matcher.py`
- `config/tuning.yaml`

**Tasks**
1. **Settings:** `embed_provider` (`ollama`|`openai`), `openai_embed_model=text-embedding-3-small`, and `vector_collection`. The embedder calls OpenAI through `reasoning/cloud_llm.py` (new `embed()` on the same way out: logged, priced, budget-checked).
2. **Text checks before embedding:**
   - stored startup texts are public;
   - Ask HubDrive's area summaries pass the partner-term check;
   - free search queries typed by colleagues are not stored anywhere new.
3. **`scripts/reembed_openai.py`:**
   - builds a **new** collection `startups_oai` (1536 dimensions) next to the old one;
   - re-embeds every startup in batches of 100 (one request each);
   - is resumable, and its dry run shows the count and the cost.
4. **Recalibrate before switching.**
   - **Similarity:** measure the similarity of the 556 duplicate pairs merged by a person and the 760 rejected ones in both spaces. Set `dedup_review_threshold` and the auto-match thresholds in the new space at the same false-match rate.
   - **Search:** check semantic search on 10 saved queries for overlap with today's results.
5. **Switch:** set `vector_collection=startups_oai` and `embed_provider=openai`. The old collection stays for rollback.

**Do not:**
- overwrite or delete the old collection;
- switch before the thresholds are recalibrated (the cosine scales differ).

**Done when:**
- The re-embed is complete.
- The new thresholds are recorded with their measurements.
- Semantic search and duplicate staging work on the new collection.
- Rolling back is one setting.

## Phase G6 — Measure, then switch on

> **Measured 15 Dec 2026** (`validation/cloud_bench/bench_20261215_0728.json`; the local baseline is from 8 Dec).
>
> | Job | Result | Cost per 1,000 calls | Time per call |
> |---|---|---|---|
> | Extraction, Luna with the GPT prompt | real companies found 10/15, the same as local; junk 0/7 (local 2/7) | $0.34 (Sol: $5.25) | 5 s |
> | "Is it a startup?" | Sol 82%, Luna 74%, local 74% | — | — |
> | Duplicates | Sol: 20 right, 5 unsure. Luna: 14 right, 13 unsure. Local: 21 right, 4 unsure | — | — |
> | Classification | Luna and Sol agree on 87% of industries | — | — |
> | Ask HubDrive | hand-picked startups found: Luna 10/16, Sol 9/16 (Sol is stricter) | Sol $9.60 | Sol 14 s |
>
> **Projected spend at the 8 Dec volumes:** about $13–15 a month.

**Tasks**
1. `scripts/bench_cloud_task.py` gets the sides `fast` (Luna), `smart` (Sol), and `local` where the Mac still has it. It reruns all jobs on the 8 Dec sets plus the new chunking. The report is saved in `validation/cloud_bench/`.
2. **Per job, the owner sees:** quality, seconds and dollars per 1,000 calls. Then `llm_mode=cloud` is set.
3. **One watched week:**
   - spend per day against the expected ~$1;
   - failures;
   - Review Inbox volume, compared with the week before.

**Done when:** a week runs in cloud mode under the expected spend, with no unexplained failures.

## After this plan

Hosting (Docker setup, a Hetzner server in Germany, address and HTTPS, data move, a week of running alongside the Mac). Separate plan, once G6 is done. With no local model, an 8 GB server is enough.

## Order

G0 → G1 → G3 → G4 → G2 → G5 → G6.

- **G0 first:** money and tiers must hold before anything else switches.
- **G3 before G2:** the private paths must be safe before cloud mode can be the default.

Sources for prices:
- [GPT-6.1 Sol vs Terra – aiganak](https://aiganak.com/llm-api-pricing/compare/gpt-6.1-sol-vs-gpt-6.1-terra/)
- [GPT-6/6.1 pricing – createchz](https://createchz.com/ai-costs/gpt-6-pricing/)
- [OpenAI API pricing – BenchLM](https://benchlm.ai/openai/api-pricing)
- [GPT-6 Luna pricing – aipricing.guru](https://www.aipricing.guru/models/gpt-6-luna/)
