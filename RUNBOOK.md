# VC Scouting System — Operations Runbook

**Last verified working: 13 Aug 2026.** Machine: Mac mini (M4, 24 GB), `~/vc-scouting-system/vc-scouting-system`.

This is the single source of truth for running, checking, and repairing the system. It is written to be usable by someone who did not build it.

**Looking for an explanation rather than a command?** [OWNER_GUIDE.md](OWNER_GUIDE.md) covers the same system in plain language — what it does, why the design decisions were made, and which alarming messages are harmless. This file stays deliberately terse and command-first; that one explains. Keep both in step when you change either.

---

## 1. The 60-second health check

Run these three. If all three look right, the system is fine — everything else in this document is for when they don't.

```bash
cd ~/vc-scouting-system/vc-scouting-system

curl -s http://localhost:8000/health          # → {"status":"ok","startups_in_db":2974,"worker":{"alive":true,...}}
docker ps --format "table {{.Names}}\t{{.Status}}"   # → 3 containers, all (healthy)
launchctl list | grep -E "vcscouting|gthub"   # → com.vcscouting.api AND com.vcscouting.worker have a real PID
cat press_monitor/_last_run.json              # → {"status":"sent", ...} from this morning
```

**What "right" looks like:**

| Check | Healthy output | Meaning |
|---|---|---|
| `/health` | `{"status":"ok","startups_in_db":<number>,"worker":{"alive":true}}` | API + Qdrant alive, and the worker beat within the last 30 s. The number only ever grows. `"alive": false` means nothing queued will run — see §4.1b. |
| `docker ps` | `vc_postgres`, `vc_qdrant`, `vc_searxng` — all `(healthy)` | Databases + search fallback up. |
| `launchctl list` | `com.vcscouting.api` and `com.vcscouting.worker` each show a **number** in column 1 | Both services running. `-` means dead. |
| `_last_run.json` | `"status": "sent"` (or `not_published` / `no_matches`) dated today | This morning's press run. `"status": "failed"` carries the error. A date older than today, or no file at all, means the 08:00 job didn't run — check `logs/pressmonitor.error.log`. |

For `com.vcscouting.dockerstack` and `com.gthub.pressmonitor`, a `-` in column 1 is **normal** — they are one-shot jobs, not services. They only hold a PID while actually running. Column 2 is their last exit code; `0` = last run succeeded.

`press_monitor/_last_run.json` exists because of a real silent failure: on
16 Sep the 08:00 run died on a Playwright timeout and the only evidence was a
traceback inside a 65 MB log plus a `1` in that exit-code column. The file
gives you the same answer in one command. **There is still no alerting** — a
failure is discoverable, not announced. Deciding who should receive a failure
email (the digest list is colleagues, who shouldn't get technical notices) is
a call for you to make.

---

## 2. What runs by itself

Nothing here needs a human. This is the full unattended schedule.

Since 9 Nov 2026 the schedule and every run live in the **worker** process
(`com.vcscouting.worker`, `worker/main.py`), not in the API. The API only puts
work in a queue (the `jobs` table) and serves the dashboard, so restarting the
API never interrupts a sweep. Restarting the worker puts its running jobs back
in the queue and the next start resumes them (a sweep starts its current
source again).

| When | Job | What it does | Where it's defined |
|---|---|---|---|
| **Mon + Thu 05:00** | Full sweep | RSS → accelerators → universities → newsletters. The main data intake. | `worker/schedule.py` |
| **Daily 08:00** | Press monitor | Downloads the Memminger Zeitung e-paper, scans for watched keywords, emails a digest. | `com.gthub.pressmonitor` (separate launchd job) |
| **Daily 13:00** | Gmail top-up | Incremental newsletter check so mail arriving between sweeps isn't delayed. | `worker/schedule.py` |
| **Nightly 02:00** | LLM explain | Local 14B model writes a plain-language explanation for pending reviews. Guidance only — never decides. | `worker/schedule.py` |
| **Nightly 03:00** | Verification recheck | Re-verifies up to 80 unverified records against their own stored source text. Local only, no web calls. | `worker/schedule.py` |
| **Nightly 04:00** | Web verify | Enriches up to 20 name-only stubs using a web search. **The only job that leaves the machine.** | `worker/schedule.py` |
| **Nightly 04:30** | Reclassify | Safety net for records whose inline classification failed. | `worker/schedule.py` |

All of the scheduled jobs queue on a single **GPU mutex**, shared by the worker and the API through Postgres (`processing/gpu_lock.py`), so they never fight each other — or a dashboard search — for Ollama. The nightly backup (00:30), review resolver (01:00/01:30, off unless enabled), is-it-a-startup check (02:30) and digest (07:00) are in `worker/schedule.py` too. The press monitor is a separate process and shares only Ollama and the Gmail credential.

**Over a month with nobody watching, expect:** ~8 full sweeps, ~30 press digests, ~30 Gmail top-ups, and the nightly maintenance jobs every night. The startup count grows; the review queue grows (see §5).

---

## 3. How you'd know something broke — and the honest gap

**There is no alerting.** Nothing emails you if the API dies. Be aware of this before relying on silence as good news.

The closest thing to a daily heartbeat is the **press-monitor digest email** (~08:05 daily). But it is an imperfect signal:

> ⚠️ **The digest is only sent on days when keywords actually match.** A no-match day sends nothing at all. So a missing digest means *either* "nothing in the paper today" *or* "the system is broken" — you cannot tell which from your inbox.

If you want certainty while away, run the §1 health check remotely, or ask someone in the office to. Two or three missed digest days in a row is worth checking.

---

### 3.1 Known data-quality gap (16 Sep 2026)

One class of extraction junk is **not** filtered and will occasionally appear
in Browse: bare academic subject titles picked up from a university page —
"Energierecht", "Konstruktion und Entwerfen", "Geschichte und Theorie der
Architektur". Faculty *role* titles ("Stud.Dekan …", "Wissenschaftliche
Leitung …") **are** now caught by `academic_office_pattern` in
`config/tuning.yaml`.

Subject titles are deliberately left uncaught: every rule broad enough to
match them also matches plausible real company names, and that check deletes
the whole record rather than one field. If you see one, delete it by hand
from the Browse detail panel — that is cheaper than the false positives an
aggressive rule would cause.

---

## 4. Troubleshooting by symptom

Ordered by how likely you are to hit it. Every fix here is safe to run.

### 4.1 API not responding / dashboard won't load

```bash
launchctl list | grep vcscouting          # is it running?
tail -50 logs/api.error.log               # why did it stop?
launchctl kickstart -k gui/$(id -u)/com.vcscouting.api   # restart it
```

The service has `KeepAlive`, so it restarts itself every 10s on crash. If it's flapping, it's almost always because Postgres or Qdrant isn't up yet — fix §4.2 first, and the API recovers on its own.

### 4.1b Runs don't start / Ingestion page says "Worker offline"

```bash
launchctl list | grep vcscouting.worker   # is it running?
tail -50 logs/worker.error.log            # why did it stop?
launchctl kickstart -k gui/$(id -u)/com.vcscouting.worker   # restart it
```

Nothing is lost while the worker is down: button presses and scheduled jobs
wait in the queue and start when it is back. A job that was running when the
worker crashed is retried once; if it crashes the worker a second time it is
marked failed instead of looping.

### 4.2 Containers down / "connection refused" to Postgres or Qdrant

```bash
docker ps -a                              # look for "Exited"
docker compose up -d                      # bring everything back
docker compose restart qdrant             # or just one
cat logs/docker_stack.log                 # did the login-time job run?
```

Docker Desktop's own restart-on-reboot proved unreliable in a real reboot test, which is why `com.vcscouting.dockerstack` exists — it waits for the Docker daemon at login and runs `docker compose up -d`. If containers are down after a reboot, that job is the first thing to check.

### 4.3 Press monitor digest stopped arriving

Two independent credentials can break it. Check the log first — it names which:

```bash
tail -40 logs/pressmonitor.log            # per-day outcome, one line each
tail -60 logs/pressmonitor.error.log      # the actual error
python3 -m press_monitor.run_daily        # run it by hand, right now
```

| Log says | Cause | Fix |
|---|---|---|
| e-paper login failed | Subscription login changed/lapsed | Update `EPAPER_EMAIL` / `EPAPER_PASSWORD` in `.env` |
| SMTP / auth error | Gmail App Password revoked | Regenerate at `myaccount.google.com/apppasswords`, update `GMAIL_APP_PASSWORD` in `.env` |
| `not_published` | Sunday / holiday — no edition exists | Nothing to fix |
| `no_matches` | Paper had no watched keywords | Nothing to fix |
| `MuPDF error: cannot find XObject` | Known, harmless — see §7 | Nothing to fix |

Running it by hand **sends a real email to the real recipients**. That's usually what you want when testing, but don't run it repeatedly.

### 4.4 Gmail newsletter ingestion failing

Authentication is an **App Password over IMAP/SMTP** — not OAuth. There is no token to expire, no browser consent, no Testing/Production mode. It works until the password is manually revoked or 2-Step Verification is turned off on the account.

Check in this order:

1. `GMAIL_ADDRESS` spelled exactly right in `.env` — a one-letter typo here once caused an hours-long misdiagnosis.
2. App Password not revoked — regenerate and update `.env`.
3. `GMAIL_APP_PASSWORD` is the 16-character App Password, **not** the account login password.

```bash
curl -X POST http://localhost:8000/ingestion/newsletters   # trigger a run
grep -i "\[Gmail\]" logs/api.error.log | tail -20          # see what happened
```

### 4.5 Ollama timeouts / extraction returning nothing

```bash
ollama ps                                 # what's loaded right now
ollama list                               # what's installed
curl http://localhost:11434/api/tags      # is Ollama even up?
```

Ollama.app auto-starts at login. If it's down, open the app. The two models that must exist:

- `qwen2.5:7b-instruct` — extraction (hot path)
- `qwen3:14b` — reasoning
- `nomic-embed-text` — embeddings

If extraction returns empty arrays, confirm `qwen2.5:7b-instruct` is present and `OLLAMA_EXTRACT_MODEL` points at it.

### 4.6 A run seems stuck

```bash
curl -s http://localhost:8000/ingestion/status | python3 -m json.tool | head -40
curl -X POST http://localhost:8000/ingestion/stop         # cancel current run
```

`gpu_locked: true` with no `current_run` progressing for a long time means a job is wedged. Stopping is best-effort — an Ollama call already in flight will finish first. Restarting the API (§4.1) always clears it.

### 4.7 Everything looks broken and you want a clean slate

Safe, in this order:

```bash
cd ~/vc-scouting-system/vc-scouting-system
docker compose up -d
launchctl kickstart -k gui/$(id -u)/com.vcscouting.api
launchctl kickstart -k gui/$(id -u)/com.vcscouting.worker
sleep 15 && curl -s http://localhost:8000/health
```

This touches **no data**. Postgres and Qdrant keep their volumes.

---

## 5. The Review Inbox (the one thing that needs a human)

The pipeline never silently overwrites existing startup data. Every field change and possible duplicate is **staged** for review at `http://<mac-ip>:8000/dashboard` → Review Inbox.

**Currently ~872 pending.** This grows while you're away — that is expected and harmless. Nothing degrades if you ignore it for a month; the queue is a backlog, not an error state.

Markers: 🔴 conflict (would change a populated field) · 🟡 new info (fills a blank) · ⚠️ anomaly. Shortcuts: `j`/`k` navigate, `a` approve, `r` reject. Reject is remembered, so the same thing is not re-flagged next sweep.

**Bulk tools** (all default to a preview/dry-run and show real counts before writing):

```bash
python3 scripts/drain_review_backlog.py              # preview
python3 scripts/drain_review_backlog.py --apply      # execute

python3 scripts/clear_stale_dedup_reviews.py         # preview
python3 scripts/clear_stale_dedup_reviews.py --apply # execute
```

> 🔒 **Safety rule, non-negotiable.** When several pending reviews propose *different* values for the same field on the same record, nothing auto-applies — it goes to a human. This exists because a cleanup script once clobbered 130 fields across 92 startups by trusting stale snapshots. Every bulk path now groups by (record, field) first and refuses ties. Do not write a script that bypasses this.

---

## 6. Command reference

### Services

```bash
docker compose up -d                          # start Postgres + Qdrant + SearXNG
docker compose restart qdrant                 # restart one service
docker ps                                     # status
launchctl kickstart -k gui/$(id -u)/com.vcscouting.api      # restart API (safe mid-sweep)
launchctl kickstart -k gui/$(id -u)/com.vcscouting.worker   # restart worker (running jobs are re-queued)
launchctl list | grep -E "vcscouting|gthub"   # service status
```

### Ingestion (via API — preferred; queues on the GPU mutex)

```bash
curl -X POST http://localhost:8000/ingestion/rss
curl -X POST http://localhost:8000/ingestion/newsletters
curl -X POST http://localhost:8000/ingestion/scrape-accelerators
curl -X POST http://localhost:8000/ingestion/scrape-universities
curl -X POST http://localhost:8000/ingestion/run-all          # full sweep
curl -X POST http://localhost:8000/ingestion/stop             # cancel
curl -s http://localhost:8000/ingestion/status                # live progress

# one specific source
curl -X POST http://localhost:8000/ingestion/targeted \
  -H 'Content-Type: application/json' -d '{"source_id":"munich_startup"}'
```

### Ingestion (CLI — only when the API is **not** running)

```bash
python3 scripts/run_ingestion.py rss|accelerators|universities|all
```

> ⚠️ Never run the CLI while the API server is up. The GPU mutex is in-process and cannot guard a second process — you'd have two jobs fighting over Ollama.

### Verification

```bash
curl -X POST "http://localhost:8000/verification/recheck?limit=20"     # local only
curl -X POST "http://localhost:8000/verification/web-verify?limit=10"  # uses web search
curl -s http://localhost:8000/verification/status
```

### Press monitor

```bash
python3 -m press_monitor.run_daily            # run now (sends a real email)
tail -40 logs/pressmonitor.log
```

### Maintenance (all dry-run by default)

```bash
python3 scripts/drain_review_backlog.py [--apply]        # drain field-update backlog
python3 scripts/clear_stale_dedup_reviews.py [--apply]   # re-check duplicate backlog
python3 scripts/dedup_sweep.py [--apply]                 # merge duplicate records
python3 scripts/llm_explain.py --limit 30                # explain pending reviews
python3 scripts/apply_empty_field_reviews.py [--apply]   # fill uncontested blanks
```

### Tests

```bash
python3 -m pytest                    # full suite — 344 tests, ~17s
python3 -m pytest -k dedup           # by keyword
python3 -m pytest tests/test_reviews.py
```

Run the suite after **any** change to matching, storage, scoring, or config loaders. It runs against live Postgres/Qdrant/Ollama; test data is namespaced `PYTEST` and purged automatically — real records are never touched.

### Never run two test runs at once

**One `pytest` at a time, and not while something heavy is using the GPU.**
Break either rule and the suite invents failures that look exactly like real
bugs.

Every test shares one namespace: fixtures create `PYTEST`-prefixed rows and
`tests/conftest.py`'s autouse fixture purges everything matching `PYTEST%`
before *and* after each test. Two concurrent runs therefore delete each
other's fixtures mid-test. Measured 17 Sep, with two runs overlapping: 12
failures, then a different 15, then 54 — varying every time and escalating,
which is the tell. A single run on the same commit exits 0.

The GPU is the second trigger. Dedup matching needs a live embedding call, so
when Ollama is saturated the match doesn't happen and every test that depends
on "the second upsert finds the first" fails — the diagnostic traceback is
`assert 'new_master' == 'no_op'`. That hits `test_storage_staging`,
`test_reviews`, `test_reviews_grouped` and `test_scout_api` hardest.

So: before believing a scatter of failures in those four files, check
`pgrep -fl pytest` and `ollama ps`. And trust pytest's **exit code**, not the
dots — a truncated `tail` of `-q` output hides the `F`s and reads as a clean
run, which is exactly how this got misdiagnosed the first time.

---

### Recall (how much of a page the pipeline actually extracts)

```bash
python3 scripts/recall_test.py --source-id xpreneurs   # one source
python3 scripts/recall_test.py                          # every testable source
```

Dry run — real fetch and real extraction, but nothing is written to Postgres or
Qdrant. **It is slow and GPU-heavy**: the xpreneurs portfolio page alone took
55 minutes and 354 LLM calls to measure at 91% recall. Run one source at a
time, and not while a sweep is running.

Read the page it chose, printed under the source name. It prefers the
highest-entity-count page already known for that domain, which is often **not**
the URL in `sources.yaml` — so a result may be measuring a stale cached page
rather than the one you just changed.

---

### Sources (no restart needed — `config/sources.yaml` is re-read every run)

```bash
curl -s http://localhost:8000/sources
curl -X DELETE http://localhost:8000/sources/web/<source_id>
```

Or use the dashboard's Sources page. A malformed entry is skipped and logged, never crashes a run.

**Check whether the registered sites are still reachable** (cheap, one GET
each, safe while the API is up):

```bash
python3 scripts/check_source_health.py
```

A dead source is otherwise silent — the crawl just yields nothing. On 16 Sep
this found 6 of 25 broken: two universities had reorganised their URLs into
404s, two had certificates valid only for a hostname other than the one
registered, and one was a `https://example.com/portfolio` placeholder added
through the dashboard and never filled in.

Before repointing anything, check what the source has actually produced —
the crawler works from pages it discovers, not only the registered root, so
a failing root does not always mean a dead source (see the `startupsucht`
entry in §7):

```bash
docker exec -it vc_postgres psql -U scout -d vc_scouting -c \
  "SELECT source_url, count(*), max(extracted_at) FROM startups
    WHERE source_url ILIKE '%<domain>%' GROUP BY 1 ORDER BY 2 DESC LIMIT 10;"
```

---

## 7. Known issues that are *not* bugs

Don't spend time on these:

- **`MuPDF error: cannot find XObject resource 'img48'`** in the press-monitor log. One page of some e-paper editions has a corrupt image reference in the publisher's own PDF. Investigated 13 Aug: unfixable from our side (two PyMuPDF repair strategies failed; the page renders but yields no text). Costs at most one unscanned page out of ~40. The digest still sends.
- **Review queue growing.** Expected. See §5.
- **`com.vcscouting.dockerstack` / `com.gthub.pressmonitor` showing `-`** in `launchctl list`. Normal for one-shot jobs.
- **Log files at ~55 MB each** (`logs/api.log`, `logs/api.error.log`). No rotation is configured, but growth is ~55 MB/month against 764 GB free. Harmless. Truncate any time with `: > logs/api.log` if you want them tidy.
- **Unused Ollama models** (`qwen3.5:9b`, `gemma4:12b`, `qwen3:8b`, ~19 GB) left over from model A/B testing. Safe to remove with `ollama rm <name>` — the system does not use them.
- **`startupsucht.com`'s homepage returns 403.** Cloudflare, intermittently — it answers `curl` and Googlebot but not always a browser-shaped request. **The source is healthy**: the crawler works from the `/startup-liste-verzeichnis-<city>` pages, which return 66–199 KB of text and are the origin of 620 startups (63 of them on 14 Sep). If a reachability probe of the homepage ever tells you this source is dead, it is wrong. Don't "fix" it.
- **A run shows "failed — The worker restarted while this was running."** The worker was stopped mid-run (a deploy, a crash, a reboot). Its job was queued again and continues after the restart. Run history is in Postgres (`pipeline_runs`) since 9 Nov 2026, so it survives restarts of either service.
- **"Started — waiting for the first counters…"** on the Ingestion page. Correct and expected: a run has begun but no worker has reported a number yet. It replaces what used to be a grid of nine confident zeros. If it *stays* that way for more than a couple of minutes, then check the log.
- **Semantic search shows results before the AI analysis.** Intended as of 16 Sep. The matches take ~0.1s; the written report is a 14B call that queues behind any ingestion, so it arrives separately with its own spinner. Results appearing "without the analysis" is the feature, not a half-failure.

---

## 8. Configuration & secrets

All settings live in `config/__init__.py` (pydantic-settings), overridden by `.env`.

**`.env` is gitignored and contains real secrets. Never commit it, never paste its contents anywhere.** Keys used:

| Variable | Purpose |
|---|---|
| `GMAIL_ADDRESS` / `GMAIL_APP_PASSWORD` | Newsletter reading (IMAP) + digest sending (SMTP) |
| `EPAPER_EMAIL` / `EPAPER_PASSWORD` | Memminger Zeitung subscriber login |
| `PRESS_MONITOR_RECIPIENTS` | Comma-separated digest recipients |
| `TAVILY_API_KEY` | Primary web-search backend |
| `DATABASE_URL` | Postgres connection |
| `OLLAMA_EXTRACT_MODEL` / `OLLAMA_REASON_MODEL` | Model selection |

**Web search has a three-step fallback**, so an exhausted quota does not stop the pipeline:
`Tavily` (paid, 1000 free/month) → `SearXNG` (self-hosted, no quota, no key) → `DuckDuckGo` (scrape, fragile).

Recommended Ollama environment (shell profile or `.env`):

```bash
export OLLAMA_KEEP_ALIVE=5m          # unload idle models
export OLLAMA_MAX_LOADED_MODELS=2    # 7B extract + 14B reason together
export OLLAMA_NUM_PARALLEL=1         # one request at a time — prevents GPU oversubscription
```

### 8.1 The company GPT (GPT-6 Luna) — off until data protection approves

HubDrive can send some AI jobs to the company GPT (GT Hub's own ChatGPT, through Alois Müller's group service). It is **built but switched off** (Dec 2026). Everything about it is in `reasoning/cloud_llm.py`, and nothing else may call a cloud model (a test enforces it).

**Settings (`.env`; the key is never printed or logged):**

| Variable | Purpose |
|---|---|
| `CLOUD_LLM_ENABLED` | Master switch, default `false`. `false` = everything local, on the next call. |
| `CLOUD_LLM_BASE_URL` / `CLOUD_LLM_API_KEY` / `CLOUD_LLM_AUTH` | From IT. `AUTH` is `bearer` or `api-key` (Azure). |
| `CLOUD_LLM_MODEL` | `gpt-6-luna` |
| `CLOUD_LLM_TASKS` | Comma-separated jobs that may use it, e.g. `judge_fit,judge_entity`. Add a job only after its benchmark (plan C4) and the owner's OK. |
| `CLOUD_LLM_DAILY_CALLS` / `CLOUD_LLM_MONTHLY_CHARS` | Spending caps (3000 / 60M). At the cap the local model takes over; nothing stops. |
| `CLOUD_LLM_CONCURRENCY` | Cloud calls at once (4). |
| `CLOUD_LLM_COOLDOWN_S` | Rest after a failed call (300 s); everything is local and under the GPU lock meanwhile. |

**First connection (made-up sentence only, nothing from the database):** put the settings above in `.env` with `CLOUD_LLM_ENABLED=true` and `CLOUD_LLM_TASKS` **empty** (then no job uses it), and run
```bash
python3 scripts/cloud_llm_ping.py --i-have-approval
```
It reports whether the call works, whether the answer has the JSON shape HubDrive needs, that a person's name went out as a placeholder, the time per call, and on an error what the HTTP status usually means (401 key/auth, 404 address/model, 400 model or JSON mode). The script needs no restart; the services only pick up `.env` changes after one.

**Switch it off (or back on):** set `CLOUD_LLM_ENABLED=false` (or remove a job from `CLOUD_LLM_TASKS`) in `.env`, then restart both services:
```bash
launchctl kickstart -k gui/$(id -u)/com.vcscouting.api
launchctl kickstart -k gui/$(id -u)/com.vcscouting.worker
```

**What never leaves the Mac, whatever the settings:** the pasted partner email and its breakdown, the partner's name (a text that names any partner or use-case private term is not sent at all), people's names (replaced by `[PERSON_n]` before sending, put back after), email addresses and phone numbers. Embeddings always stay local.

**One-pagers (since 9 Dec 2026, owner's decision, decks included):** the one-pager tool may import nothing from HubDrive, so it has its own door, `templates/one_pager/cloud.py`, switched by the same `.env` lines: `onepager_draft` (text, translation, claim) and `onepager_images` (ChatGPT picks the two pictures; a person can change them) in `CLOUD_LLM_TASKS`. For a **pitch deck** the uploader must answer "Does this deck hold sensitive data?" (dashboard, or `generate.py --sensitive`): *Nothing sensitive*, or tick people's names / figures / other companies' names and/or type what else to remove. `templates/one_pager/sanitize.py` then swaps those parts for placeholders **on this Mac** (people and companies found by the local gemma4, the typed request too) and puts the real values back into the draft — the company GPT only ever sees `[FIGURE_3]` etc. No answer, or the local model unreachable: the deck is written by the local model only. Emails, phones and street addresses are always cut. Deck pictures are shown to it only when Apple's Vision framework (`tools/imagecheck`, built from its Swift source on first use) finds no text, no digits and no people, and never from a logo wall (≥6 pictures on one slide). The draft's `review.company_gpt` says what was hidden. Website-built one-pagers are public: contact details are cut, names are not replaced. Its calls are logged without text in `logs/onepager_cloud_calls.jsonl` and counted on the Company GPT card; they are not under the daily/monthly caps (a few calls per one-pager).

**Where to look:**
- Dashboard → Overview → **Company GPT** card: on/off, jobs, calls today, text sent this month, names replaced, calls kept local, last error.
- `curl -s localhost:8000/usage/cloud-llm` — the same as JSON.
- The nightly digest has a "Company GPT this month" line once it is on, and flags the limit or a failure rate above 20%.
- `cloud_llm_calls` table: one row per call — task, who, when, characters, names masked, ok or error. **Never the text.** It is the data-protection record of what left the Mac; don't put test rows in it (tests mark theirs `PYTEST`).
- `python3 scripts/pseudonymize_leakcheck.py` — read-only: how many founder names would still be readable after masking (target 0; `--no-stored` measures names HubDrive doesn't know yet).

---

## 9. Hard rules

Things that will break the system or corrupt data if ignored.

- ❌ **All inference stays local, except through the company GPT door (§8.1)** — and that only for jobs data protection has approved and the owner has listed in `CLOUD_LLM_TASKS`. Never add another cloud provider or call one from anywhere else. Other sanctioned outbound calls: web *search* (§8) and the e-paper/Gmail logins.
- ❌ **Never run the ingestion CLI while the API is running** (§6).
- ❌ **Never auto-apply a field value when multiple pending reviews disagree** (§5).
- ❌ **Never commit `.env` or anything in `credentials/`.**
- ❌ **Don't re-run `scripts/migrate_reviews.py`** unless you mean it. It drops and recreates the review table. It now refuses when rows exist, but don't test that.
- ✅ **Do a reboot rehearsal before a long absence:** `sudo shutdown -r now`, wait, log in, then run §1 with nobody touching a terminal. This exact test is what caught the Docker restart problem.

Also required for unattended survival (macOS settings, not code):

- No sleep: `sudo pmset -c sleep 0 displaysleep 0 disksleep 0`
- Docker Desktop → Settings → General → "Start Docker Desktop when you log in"
- **Automatic login** enabled — a launchd *Agent* never runs without a logged-in GUI session. A reboot without auto-login sits at the lock screen and nothing starts.

---

## 10. Dashboard

`http://127.0.0.1:8000/dashboard` — on this Mac only, since 9 Nov 2026. HubDrive no longer answers the office network directly.

**Everyone signs in, at the Mac too (since Dec 2026):** company email and password. The 6-digit code from a phone app is built but switched off (`signin_phone_code` in `config/__init__.py`; to turn it on, set it True, restart the API, and "Reset sign-in" each person so they scan the QR code). Only people on the **People** page get in; admins add them there and send the one-time link it gives. A sign-in lasts 7 days per browser. Five wrong tries lock an account for 15 minutes.
- **Locked out, or nobody can sign in** (forgotten password, lost phone, last admin gone):
  ```bash
  python3 scripts/hubdrive_people.py list
  python3 scripts/hubdrive_people.py reset you@company.de      # prints a new one-time link
  python3 scripts/hubdrive_people.py add you@company.de --name "Your Name" --admin
  ```
  Open the link on this Mac. Only someone at the Mac can do this, which is the point.
- **Only `/health`, the sign-in pages and the dashboard's own code answer without a sign-in** (`api/main.py` `PUBLIC_PATHS`). Scripts and `curl` get 401 from everything else. **Every `curl` to the API in this runbook** needs a one-hour sign-in first:
  ```bash
  TOKEN=$(python3 scripts/hubdrive_people.py token you@company.de)
  curl -b "hubdrive_session=$TOKEN" -s http://localhost:8000/ingestion/status
  ```

**Colleagues from other computers** come in through the door: HTTPS, set up in [deploy/door/README.md](deploy/door/README.md), with our own sign-in or optionally Microsoft's (believed only with `DOOR_SECRET`, and only for people on the People page). It is not switched on until IT has given the name and the certificate.
- **Who is signed in:** `/whoami`.
- **Deleting:** anyone, with a reason — it goes to the **Trash** page for 30 days (restorable by anyone; the nightly job empties older items). Only an admin can remove something for good (`processing/trash.py`).
- **Who changed what:** the **Activity** page — every edit with old and new value and the person, every delete with its reason. What others did since you last looked is flagged; the sidebar badge counts it. Every request is also in the `audit_events` table (who, when, which path), kept two years.

**Logs never keep search words.** `processing/log_privacy.py` turns query values into `…`. A log over 50 MB is gzipped into `logs/archive/` by the nightly backup job, which keeps the last 6.

Five pages: **Overview** (KPIs, charts) · **Browse & Search** (keyword + semantic, edit, delete, CSV export) · **Review Inbox** (§5) · **Ingestion** (trigger any job, live counters) · **Sources** (add/remove without editing YAML). Plus a **Regional** register page for the local SME/membership dataset.

⌘K opens a command palette. Light/dark follows the OS.

---

## 11. Escalation

If the system is down and §4 didn't fix it:

1. Capture the evidence before changing anything further:
   ```bash
   tail -200 logs/api.error.log > /tmp/api_err.txt
   tail -200 logs/worker.error.log > /tmp/worker_err.txt
   docker ps -a > /tmp/docker.txt
   launchctl list | grep -E "vcscouting|gthub" > /tmp/launchd.txt
   ```
2. The data is safe. Postgres and Qdrant use named Docker volumes that survive container removal, restarts, and reboots.
3. Worst case, the whole stack can be rebuilt from the repo: `docker compose up -d`, `python3 scripts/setup_db.py`, reinstall the launchd agents from `launchd/*.plist`.

```bash
# reinstalling launchd agents after a rebuild
cp launchd/*.plist ~/Library/LaunchAgents/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.vcscouting.dockerstack.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.vcscouting.api.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.vcscouting.worker.plist
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.gthub.pressmonitor.plist
```
