"""
Re-exports Settings so that 'from config import settings' continues to work
now that config/ is a package (which shadows the root-level config.py).
"""
from pydantic_settings import BaseSettings
from typing import Optional


class Settings(BaseSettings):
    # Database
    database_url: str = "postgresql://scout@localhost:5432/vc_scouting"  # real value in .env (DATABASE_URL)
    # Read by docker-compose.yml from the same .env; declared so Settings accepts it.
    postgres_password: str = ""

    # Qdrant
    qdrant_host: str = "localhost"
    qdrant_port: int = 6333

    # Ollama
    ollama_base_url: str = "http://localhost:11434"
    ollama_embed_model: str = "nomic-embed-text"
    ollama_reason_model: str = "qwen3:14b"
    # Which model adjudicates the duplicate pairs no rule can settle
    # (processing/dedup_adjudicator.py). Defaults to the local reasoner so
    # it works with no account; point it elsewhere once a cloud key exists.
    # Volume is tens of pairs, so this is a cheap first thing to move.
    adjudicator_model: str = ""
    ollama_extract_model: str = "qwen2.5:7b-instruct"  # hot-path extraction; override via OLLAMA_EXTRACT_MODEL

    # Discord
    discord_bot_token: Optional[str] = None

    # Gmail (IMAP/SMTP via App Password — Phase PM, 12 Aug 2026)
    #
    # Switched from OAuth (see git history, commit 72713ae) after the OAuth
    # client's Testing publishing status turned out to force a full
    # interactive browser re-consent every 7 days regardless of activity —
    # workable for a human-driven tool, not for an unattended 8am launchd
    # job. Moving to Google's verified/Production OAuth tier would need a
    # paid CASA security assessment for gmail.readonly (a Restricted scope,
    # not just Sensitive) — disproportionate for a single dummy account.
    # App Passwords sidestep Google's OAuth consent machinery entirely: no
    # Testing/Production split, no scheduled expiry, no browser click, ever,
    # until the password is manually revoked.
    #
    # (The ORIGINAL app-password attempt that motivated the OAuth switch was
    # misdiagnosed at the time as "Google's risk-scoring" — git history for
    # commit 72713ae shows the real cause was a one-letter typo in the
    # configured address, nothing wrong with app passwords themselves.)
    #
    # Requires 2-Step Verification enabled on the account, then an App
    # Password generated at myaccount.google.com/apppasswords. Still used by
    # gmail_credentials_path? No — that file/path is now unused; kept only
    # so an old .env pointing at it doesn't hard-fail on a missing setting.
    gmail_credentials_path: str = "./credentials/gmail_credentials.json"
    gmail_address: Optional[str] = None       # the account's own address
    gmail_app_password: Optional[str] = None  # 16-char App Password, NOT the login password
    gmail_imap_host: str = "imap.gmail.com"
    gmail_imap_port: int = 993
    gmail_smtp_host: str = "smtp.gmail.com"
    gmail_smtp_port: int = 465  # SMTP over SSL

    # Press monitor (Phase PM, 4 Aug 2026) — daily Allgäuer/Memminger Zeitung
    # e-paper scan for GreenTech Hub / portfolio / partner mentions.
    # epaper_* are a real subscriber login (Corinna's), never committed.
    # Sending reuses the gmail_address/gmail_app_password above — see
    # ingestion/gmail_auth.py.
    epaper_email: Optional[str] = None
    epaper_password: Optional[str] = None
    epaper_region: str = "ME"       # Memmingen — the Memminger Zeitung edition
    epaper_publication: str = "Memminger Zeitung"
    press_monitor_recipients: str = "corinna.tappe@gt-hub.de,stefan.lenz@gt-hub.de"  # comma-separated

    # ── Instagram business-account insights (Phase IG, 6 Aug 2026) ───────────
    # Monthly/quarterly reporting on OUR OWN company Instagram account, via
    # the OFFICIAL Meta Graph API only. Read-only by construction: the token
    # carries instagram_basic + instagram_manage_insights + pages_read_engagement
    # and NOTHING else, so it is not capable of posting, commenting, following
    # or messaging even if code tried. Scraping / browser-automating
    # instagram.com is the one real path to a business account being
    # restricted, and is prohibited outright — see instagram_insights/README.md.
    #
    # Default OFF: the owner's staged-rollout requirement. Nothing collects
    # until this is explicitly flipped on after a manual probe + manual run
    # have both been verified. Also the kill switch — set False to stop all
    # collection without uninstalling the launchd jobs.
    ig_enabled: bool = False
    ig_token_path: str = "./credentials/instagram_token.json"  # gitignored via credentials/*.json
    # "instagram_login" (default): "Business Login for Instagram" — the
    # account authenticates directly, no Facebook Page needed. Confirmed 6 Aug
    # 2026 to be this project's actual account (Instagram-only, no linked
    # Page). Data host graph.instagram.com; tokens last 60 days and MUST be
    # refreshed (no never-expire System User option without a Page).
    # "facebook_login": the older Page-mediated path (graph.facebook.com),
    # which DOES support a never-expiring Business Manager System User token
    # — only relevant if a Facebook Page is linked later.
    ig_auth_mode: str = "instagram_login"
    # Pinned by scripts/ig_probe.py on its first successful run so the daily
    # job never has to re-resolve it (one fewer call, one fewer failure mode).
    ig_user_id: Optional[str] = None
    # Graph API version. Metric names churn between versions (impressions and
    # video_views were both retired in favour of `views` in v22.0), so this is
    # pinned deliberately rather than tracking "latest" — an unannounced
    # rename would otherwise silently blank a column. ig_probe.py validates it.
    ig_api_version: str = "v23.0"
    # Refresh a long-lived user token once it is this many days old. Meta's
    # long-lived tokens last 60 days and can only be refreshed while still
    # valid, so 30 leaves a full month of slack for an unattended machine.
    # Irrelevant (and skipped) if a Business-Manager System User token is used,
    # which never expires — that is the recommended setup for this box.
    ig_token_refresh_days: int = 30
    # Hard per-run cap on Graph API calls. Meta allows 200/hour/account; a
    # daily collection needs ~10-20. This is a safety net against a loop bug
    # turning into rate-limit abuse, following the same "one blunt per-run
    # cap" pattern as web_verify_chain_limit above.
    ig_max_calls_per_run: int = 60
    ig_report_recipients: str = ""  # comma-separated; empty = report emailing disabled

    # ── Google Places (Phase RC-3, regional discovery) ───────────────────────
    # The ONLY paid data source in this project. Optional: without a key the
    # regional register still works from Wikidata + Wikipedia + OSM, it just
    # reaches lower recall. Pro-tier fields cost ~$32 per 1000 calls, so a full
    # 50 km sweep is roughly $20-30 — always run the estimate first.
    google_places_api_key: Optional[str] = None
    # Hard stop on calls per sweep. Like web_verify_chain_limit for Tavily,
    # this batch cap is the only cost control that exists — there is no quota
    # accounting anywhere. Raise it deliberately, never by reflex.
    google_places_max_calls: int = 200
    # Tile radius in km. Smaller = better coverage in dense towns, more calls.
    google_places_tile_km: float = 4.0

    # Tavily (Phase W web verification search backend, 24 Jul — replaces the
    # DuckDuckGo HTML scrape, which an anti-bot block made unreliable; see
    # ingestion/web_search.py's module docstring for the full evaluation).
    # Optional — if unset, ingestion.web_search falls back to SearXNG/DuckDuckGo.
    tavily_api_key: Optional[str] = None
    # Optional. Only the trial/benchmark scripts read this — no pipeline
    # path calls a cloud model. Put it in .env like every other secret
    # here (gitignored) rather than exporting it per shell.
    anthropic_api_key: Optional[str] = None

    # Cloud model (GPT-6 Luna via the company group's GPT service) — OFF until
    # data protection approves; public tasks only, ever. reasoning/cloud_llm.py
    # is the only code that may call it and explains every setting. The key
    # goes in .env like every other secret here.
    cloud_llm_enabled: bool = False
    cloud_llm_base_url: str = ""
    cloud_llm_api_key: Optional[str] = None
    cloud_llm_model: str = "gpt-6-luna"
    cloud_llm_tasks: str = ""            # e.g. "judge_fit,judge_entity" — after each wins its benchmark
    cloud_llm_auth: str = "bearer"       # "bearer" | "api-key" (Azure)
    cloud_llm_timeout: float = 60.0
    # Left out of the request when None (8 Dec 2026: gpt-6-luna refuses
    # temperature=0 — "unsupported_value" — and takes only its default).
    cloud_llm_temperature: Optional[float] = None
    # gpt-6-luna thinks before it answers, and the thinking counts against the
    # answer limit: HubDrive's tight local limits cut its JSON off (8 Dec 2026).
    # Only tokens actually used are billed, so the ceiling is raised for free.
    cloud_llm_min_output_tokens: int = 2000
    # "low" / "medium" / "high" when the model accepts it; None leaves it out.
    cloud_llm_reasoning_effort: Optional[str] = None
    # C3 (Dec 2026): speed and cost. Cloud calls skip the GPU lock and run
    # side by side; a cap stops spending (the local model takes over, a sweep
    # never stops); after a failure the cloud rests a few minutes.
    cloud_llm_concurrency: int = 8
    cloud_llm_cooldown_s: int = 300
    # G1 (15 Dec 2026): where the AI runs.
    #   local   only the Mac's Ollama models (as before Dec 2026)
    #   hybrid  the company GPT for the jobs in cloud_llm_tasks, else local,
    #           and local as the fallback when a cloud call fails (the default)
    #   cloud   every job on the company GPT; no local model is ever called —
    #           a failed call is retried, then the job fails visibly
    # Embeddings stay on Ollama until IT enables an OpenAI embedding model.
    # Owner, 15 Dec 2026: a duplicate pair may also be merged when the company
    # GPT says "same company" with high confidence AND the records share their
    # own website domain or a founder (processing/auto_merge.model_and_signal).
    # Snapshot and Undo as every merge; the backup gate still applies.
    auto_merge_model_signal: bool = True
    # Owner, 15 Dec 2026: a field the research step looked up is APPLIED when
    # the company GPT picks a proposed value with high confidence and cites a
    # page on the startup's own website (never website/name). Logged, undoable.
    research_apply_own_site: bool = True
    # Review Inbox agent (plans/AGENTIC_INBOX_PLAN.md): dollars one run may
    # spend on the company GPT, and per night for new questions.
    agent_run_usd: float = 15.0
    agent_nightly_usd: float = 1.0
    # The nightly run (01:45, after the resolver). Plan gate: on once a week
    # of the owner's undos shows the agent can be left alone.
    agent_nightly_enabled: bool = False
    agent_max_turns: int = 10
    # Founding years (22 Dec 2026, processing/founding_year.py): records checked
    # a night, and the free Tavily searches always left for everything else.
    founding_year_nightly_limit: int = 30
    founding_year_search_reserve: int = 100
    # Self-stop: more than this share of the last `window` actions of one kind
    # undone by people -> that kind pauses until the owner turns it back on.
    agent_undo_stop_rate: float = 0.10
    agent_undo_window: int = 50
    resolver_max_paid_searches: int = 20       # paid search only when the free engines find nothing
    llm_mode: str = "hybrid"
    # G2: how much text one extraction call reads when the company GPT does it
    # — whole pages instead of the 1,800-character pieces the 7B needed, so
    # every company is read with its own context (fewer calls, less
    # cross-attribution); and how many bare names go in one logo-grid call.
    cloud_chunk_chars: int = 12000
    cloud_names_per_chunk: int = 60
    # G0 (15 Dec 2026, owner): two tiers and a dollar budget.
    #   fast  = volume work (extraction, labels, classification, site strategy)
    #   smart = judgement work (Ask, duplicates, "is it a startup?", reviews, one-pagers)
    # Swap either for gpt-6.1-terra in .env without code changes.
    cloud_llm_model_fast: str = "gpt-6-luna"
    cloud_llm_model_smart: str = "gpt-6.1-sol"
    # $ per 1M tokens: input, cached input, output (third-party list prices,
    # Dec 2026 — check OpenAI's page). JSON so .env can override it.
    cloud_llm_prices: str = ('{"gpt-6-luna": [0.10, 0.01, 0.50], "gpt-6.1-terra": [1.0, 0.05, 5.0], '
                             '"gpt-6.1-sol": [2.0, 0.10, 10.0]}')
    # The month's budget for the company GPT. At downgrade_at the smart tier
    # runs on the fast model; at 100% background work pauses until the 1st and
    # what a person starts keeps working on the fast model.
    cloud_llm_monthly_usd: float = 60.0
    cloud_llm_downgrade_at: float = 0.8

    # SearXNG (11 Aug 2026) — self-hosted, free web-search fallback used
    # BETWEEN Tavily and the DuckDuckGo scrape. Runs as the `searxng` service
    # in docker-compose.yml; see the comment there and
    # ingestion/web_search.py for why it exists. No API key: it's our own
    # container. Only the base URL is configurable (e.g. if the port is ever
    # remapped, or a shared instance is used instead of the local one).
    searxng_url: str = "http://localhost:8888"

    # Exa + Serper (27 Oct 2026) — paid backups once Tavily's credits ran low.
    # Tried after SearXNG: Exa (dollar credit, $0.007 a search), then Tavily,
    # then Serper (a ONE-TIME 2,500 searches, so last). Monthly caps are
    # counted locally in search_usage_path; see ingestion/web_search.py.
    exa_api_key: Optional[str] = None
    serper_api_key: Optional[str] = None
    exa_monthly_usd: float = 5.0
    # Exa has no balance API, so the dashboard estimates what is left as this
    # starting credit minus recorded spend. Raise it in .env after a top-up.
    exa_credit_usd: float = 10.0
    serper_monthly_cap: int = 300
    search_usage_path: str = "logs/search_usage.json"

    # API
    api_host: str = "127.0.0.1"   # launchd/com.vcscouting.api.plist sets the real one; this Mac only
    api_port: int = 8000
    log_level: str = "INFO"

    # Signing in (processing/accounts.py, Dec 2026). Everyone signs in — at
    # the Mac too — with a password and a 6-digit phone code, and only people
    # on the People list get in (api/identity.py).
    session_days: int = 7               # a sign-in lasts this long on one browser
    invite_days: int = 7                # an invite or reset link works this long
    password_min_length: int = 8
    # The 6-digit code from an authenticator app, on top of the password. Off
    # for now (1 Dec 2026, owner: everyone uses their company email). Turning
    # it on: set True, restart the API, then "Reset sign-in" each person on the
    # People page — their new link shows the QR code to scan. Until then a
    # person without a connected phone can't sign in.
    signin_phone_code: bool = False
    # 8 Dec 2026 (GT Hub, for hosting): 3 wrong tries lock the account until
    # an admin unlocks it on the People page. signin_lock_minutes > 0 would
    # make the lock lift by itself after that long instead.
    signin_max_failures: int = 3
    signin_lock_minutes: int = 0

    # Team access (hosting groundwork, 24 Nov 2026 — deploy/door/README.md).
    # Optional, for when IT sets up Microsoft sign-in: "the door", a proxy on
    # the Mac that does HTTPS and Microsoft sign-in, then passes the request
    # on with the marker below set to door_secret and the signed-in person's
    # email. Only a request carrying the secret is believed, and the email
    # must still be on the People list. Empty door_secret = the door is off
    # and Microsoft sign-in is ignored.
    door_hostnames: str = ""        # comma-separated names colleagues type, e.g. "hubdrive.example.de"
    door_marker_header: str = "X-HubDrive-Door"
    door_user_header: str = "X-Auth-Request-Email"
    door_secret: Optional[str] = None   # .env only (DOOR_SECRET); the same value as in deploy/door/door.local.env

    # Ask HubDrive (processing/use_case.py). The pasted email can name the
    # partner and people: it is blanked after this many days; the needs and
    # the results it found stay.
    usecase_raw_text_days: int = 90
    usecase_candidates_per_area: int = 20     # ranked from the database, then judged by the model
    usecase_judge_batch: int = 5              # startups per judging call
    # U2 web search: pages read per need, and how much of each page.
    usecase_web_pages: int = 6
    usecase_web_page_chars: int = 7000
    # U5 site watch: news searches per week (free search only).
    site_watch_news_limit: int = 50
    # Who the outreach drafts are signed by (U4); editable per draft.
    outreach_signature: str = "GT Hub Team"

    # Worker Queue
    max_qwen_workers: int = 1    # Raise via env MAX_QWEN_WORKERS; keep at 1 on Mac Mini
    page_queue_size: int = 5     # Max pages buffered between crawler and chunker
    chunk_queue_size: int = 20   # Max chunks buffered between chunker and Qwen workers
    storage_queue_size: int = 50 # Max startup dicts buffered before storage

    # Crawl reach (Phase 23 Jul — coverage/recall fix). The old hardcoded
    # max_pages=10 was spent on top-level nav before the crawler ever reached a
    # startup profile (diagnosed via scripts/probe_page.py). Raised + made the
    # frontier priority-ordered so detail/portfolio pages are visited FIRST.
    crawl_max_pages: int = 25     # pages per source per run (was a hardcoded 10)
    crawl_max_depth: int = 3      # link-hops from the entry URL (was a hardcoded 2)
    # Max "load more" clicks / infinite-scroll steps on a rendered directory
    # page. Each click loads more of the list but adds extraction volume, so
    # this is the completeness-vs-speed knob. munich-startup's full startup
    # list needs ~29 clicks (10K → 350K chars); default is a middle ground.
    crawl_max_load_more: int = 15

    # Adaptive pipeline (Phase R, 31 Jul — self-adapting web extraction).
    # How long a learned SiteProfile is trusted before a fresh probe is due,
    # so a site redesign is eventually noticed even if the recall audit
    # (Phase R-5) never sees the specific page again. status="pinned"
    # profiles are exempt — the manual override that replaces per-site
    # hand-tuning never expires on its own.
    site_profile_ttl_days: int = 30
    # Phase R-3 kill switch. The deterministic structural strategy (Phase
    # R-1) always runs first and is never blocked on this — the LLM only
    # adjudicates it, so turning this off just means every profile stays
    # deterministic-only, exactly like before R-3 shipped.
    site_strategy_llm_enabled: bool = True
    # Phase R-4 kill switch. False = every page uses PageStrategy.DEFAULT,
    # reproducing the pre-Phase-R pipeline byte-for-byte (SiteProfile still
    # populated but unread). True threads the learned/adjudicated structural
    # strategy through fetch → chunk → extract for real. Turned on by
    # default 4 Aug — R-0 through R-7 were built, tested, and verified
    # (validation/R*_VERIFICATION.md) specifically to replace the blind
    # "≥12 alt texts = logo grid" heuristic with real per-page layout
    # analysis; a hochschule-biberach.de crawl on the OLD (off) path is what
    # produced ~124 fake "startups" from a photo carousel the same week —
    # exactly the failure class this flag exists to prevent. Set False in
    # .env to fall back to the old behaviour if a live source ever regresses.
    adaptive_pipeline_enabled: bool = True
    # Phase R-5 — recall audit + auto-retry. A page is a "shortfall" when it
    # expected entities, actual recall fell below this ratio, AND the
    # absolute gap clears recall_shortfall_min_gap (the floor stops thrash
    # on small pages, where a 1-of-3 miss is a huge ratio but a trivial
    # absolute loss). Phase B retries at most recall_retry_max_pages worst
    # offenders, spending at most recall_retry_max_calls added Qwen calls
    # across all of them combined — a hard ceiling so a bad retry can't
    # silently double a run's cost.
    recall_shortfall_ratio: float = 0.6
    recall_shortfall_min_gap: int = 5
    recall_retry_max_pages: int = 3
    recall_retry_max_calls: int = 30
    # Phase R-6 — detail-page following. A name-only logo grid's per-company
    # detail links come out of the SAME max_pages budget as everything else
    # (never a separate allowance), capped at this share so enrichment can
    # never starve the listing crawl itself of its own page budget.
    crawl_detail_page_share: float = 0.6

    # Deduplication / entity matching (Phase S-3 — multi-signal matcher)
    # All tunable via .env so matching behaviour can be calibrated against real
    # data without a code change. Weights should sum to ~1.0.
    dedup_block_top_n: int = 10           # candidates pulled from Qdrant for scoring
    dedup_merge_threshold: float = 0.82   # weighted score >= this  -> auto-merge
    dedup_review_threshold: float = 0.55  # in [review, merge)       -> flag for human review
    # Location carries ZERO weight (owner decision, 4 Aug). Many genuinely
    # different startups share a city/country simply by being in the same hub
    # (Munich, Berlin, Zurich), so location agreement is not identity evidence.
    # It was first removed from _classify's num_strong pattern-count, but kept
    # leaking through THIS weighted aggregate: 0.15 stacked with a
    # generically-elevated embedding score (same-industry vocabulary) was still
    # enough to cross dedup_review_threshold and stage a review for two
    # completely differently-named companies. Still computed and shown in each
    # review's `evidence` for human context — just never scored.
    #
    # The other four weights are RENORMALIZED to sum to 1.0 (from the original
    # 0.30/0.30/0.10/0.15, which summed to 0.85 once location's 0.15 was
    # dropped). Without this the weights silently violated the "should sum to
    # ~1.0" rule above and dedup_review_threshold=0.55 became an effective
    # 0.647 bar — measured live: genuine duplicates like "Quantum Diamonds ~
    # QuantumDiamonds" and "Bugsense Diagnostics ~ Bugsense" fell below it and
    # reclassified as no_match. Renormalizing keeps each remaining signal's
    # RELATIVE importance identical to before and leaves the threshold
    # meaning exactly what it always meant.
    dedup_weight_name: float = 0.353       # name string similarity
    dedup_weight_embedding: float = 0.353  # whole-record embedding (semantic) similarity
    dedup_weight_location: float = 0.0
    dedup_weight_founded_year: float = 0.118
    dedup_weight_founders: float = 0.176   # founder-name overlap
    dedup_llm_judge: bool = False         # legacy inline judge — kept off; Layer 4 is now async explanation only

    # Phase S-3b — data-stewardship matcher
    # Multi-tenant / shared domains that must NOT be treated as an identity
    # signal (many unrelated startups share them). Comma-separated in .env.
    dedup_multitenant_domains: str = (
        "linkedin.com,twitter.com,x.com,facebook.com,instagram.com,medium.com,"
        "substack.com,beehiiv.com,notion.site,notion.so,github.io,github.com,"
        "webflow.io,linktr.ee,youtube.com,crunchbase.com,angel.co,wefunder.com,"
        "eu-startups.com,gmail.com,google.com"
    )
    # Phase X-4 (5 Aug): cap on how many name-only stubs one chained
    # post-ingestion web-verify pass may process. Each record costs exactly one
    # outbound search call, and ingestion/web_search.py has NO rate limiting,
    # quota accounting or daily cap of any kind — this batch limit is the only
    # cost control that exists, so a single large logo-grid source must not be
    # able to fire hundreds of searches. The nightly 04:00 job remains the
    # backlog drain; this chain exists for freshness, not throughput.
    web_verify_chain_limit: int = 25

    # ── Review resolver (Phase 2, plans/REVIEW_INBOX_AUTONOMY_PLAN.md) ───────
    # Default OFF: same staged-rollout requirement as ig_enabled above.
    # Nothing runs unattended until scripts/resolve_reviews.py has been run
    # by hand, its output checked against real records, and the owner has
    # explicitly turned this on. Also the kill switch — set False to stop
    # the nightly job without removing it from the scheduler.
    resolver_enabled: bool = False
    # Max field_update GROUPS and max possible_duplicate reviews judged per
    # scheduled run (independent budgets). ~6s/call measured locally: 120
    # duplicate reviews is ~12 min, comfortably inside the 01:00-02:00
    # window ahead of the explain job.
    resolver_nightly_limit: int = 120
    # Phase 3 (research loop). There is no quota accounting for Tavily
    # anywhere in this codebase — this hard per-run cap is the only cost
    # control that will exist, same "blunt cap" pattern as
    # web_verify_chain_limit and ig_max_calls_per_run above.
    resolver_max_searches: int = 40

    # A2 (autonomy plan): rule-based merge of identical-name duplicates —
    # processing/auto_merge.py. Default OFF, same staged-rollout rule as
    # resolver_enabled: nothing merges unattended until a person has read a
    # dry-run (scripts/resolve_reviews.py --auto-merge) and switched it on.
    # Also refuses to run without a fresh backup, regardless of this flag.
    auto_merge_enabled: bool = False
    auto_merge_nightly_limit: int = 50
    # Whole-database identical-name sweep after auto_merge (7 Oct 2026): the
    # Deduplicate button's rule, run nightly. Merges per night (each re-embeds).
    dedup_sweep_nightly_limit: int = 150

    # A4: a field earns auto-apply of a high-confidence model pick only when
    # humans have agreed with that field's picks this often, over this many
    # distinct decisions, inside this window — processing/trust.py. Recomputed
    # from the ledger at every use, so it is revoked the moment agreement
    # slips. Every field starts with none.
    trust_min_decisions: int = 30
    trust_min_agreement: float = 0.95
    trust_window_days: int = 90

    # A5: daily owner digest (processing/digest.py), sent from the API process.
    # Comma-separated. EMPTY = disabled — deliberately NOT defaulted to
    # press_monitor_recipients (those are other people, and this is a system
    # status mail). Nothing is ever sent until someone sets an address.
    digest_recipients: str = ""

    # How long a suppression created by a machine (resolver "keep the stored
    # value", adjudicator "different company") lasts before the change may be
    # proposed again. Human rejections never expire.
    machine_suppression_days: int = 90

    # The resolver does not re-judge a review it judged within this many days
    # unless its inputs changed. The model runs at temperature 0, so
    # re-asking gives the same answer; without this the same oldest reviews
    # (the ones it can never close — same_company, insufficient_evidence,
    # none_fit) were re-judged every night and everything behind them starved.
    resolver_rejudge_days: int = 7

    # Pattern-decision thresholds (evidence patterns, not a single linear gate)
    dedup_strong_signal: float = 0.80     # a per-signal value >= this counts as "strong"
    dedup_anomaly_gap: float = 0.30       # domain strong but best other signal below this -> anomaly

    # Literal description-overlap VETO (4 Aug). Embedding similarity alone is
    # too forgiving between two different companies that merely share industry
    # vocabulary ("AI-powered platform for X") — measured live on the real
    # pending backlog, pairs like "Vaeridion ~ Bai Soft GmbH" scored emb 0.78
    # with ZERO literal description overlap. When two descriptions share no
    # literal content AND the names differ, that is decisive evidence they are
    # NOT the same company, whatever the embedding says.
    #
    # Deliberately a veto only, never a positive signal (hence no weight in the
    # aggregate score): the same measurement found the HIGH-overlap end is not
    # duplicates either — pairs like "Collimate Health ~ Causa Prima" share a
    # 1.0-identical description with completely different names, which is the
    # extraction cross-attribution bug, not identity. Scoring high overlap UP
    # would have made those worse.
    dedup_text_overlap_veto: float = 0.05        # overlap below this = no shared literal content
    dedup_text_overlap_name_ceiling: float = 0.5 # ...and names below this = veto the pair

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
