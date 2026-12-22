"""
What the worker runs for each job kind (processing/jobs.KINDS).

Every handler is `async def handler(params: dict, job: dict) -> dict | None`.
The return value is stored as the job's result. A handler that raises marks the
job failed; ScoutController runs never raise (their outcome is on the run
record), so for those the job is "done" and the run says how it went.

The nightly handlers were the _scheduled_* functions in api/main.py until the
API/worker split (Phase 3, Nov 2026); their bodies and the reasoning in their
docstrings moved here unchanged.
"""
import asyncio
import logging
from datetime import datetime

logger = logging.getLogger(__name__)


def _controller():
    from processing.scout_controller import scout_controller
    return scout_controller


async def _in_thread(fn, *args):
    return await asyncio.get_event_loop().run_in_executor(None, fn, *args)


# ── Ingestion and verification (dashboard buttons) ──────────────────────────

async def rss(p, job):
    """RSS, then a local-only recheck of whatever it found (Phase AR-1)."""
    await _controller().run_rss_then_recheck(max_entries=p.get("max_entries", 50))


async def scrape(p, job):
    """One web source; name-only stubs are web-verified right after (Phase X-4)."""
    await _controller().run_web_source_then_verify(p["url"], p.get("source_type", "general"))


async def scrape_accelerators(p, job):
    await _controller().run_accelerators()


async def scrape_universities(p, job):
    await _controller().run_universities()


async def newsletters(p, job):
    await _controller().run_newsletters_then_recheck(
        max_messages=p.get("max_messages", 50), days=p.get("days", 90))


async def run_all(p, job):
    """
    The twice-weekly full sweep: RSS -> accelerators -> universities ->
    newsletters, run sequentially through the controller (each source
    acquires the GPU mutex in turn, so nothing overlaps).
    """
    await _controller().run_all()


async def targeted(p, job):
    await _controller().run_targeted(
        kind=p.get("kind"), source_id=p.get("source_id"), url=p.get("url"),
        source_type=p.get("source_type", "general"), run_id=p.get("run_id"))


async def recheck(p, job):
    await _controller().run_recheck(limit=p.get("limit", 20))


async def web_verify(p, job):
    await _controller().run_web_verify(limit=p.get("limit", 15))


async def recheck_selected(p, job):
    await _controller().run_recheck_selected(p["ids"])


async def web_verify_selected(p, job):
    # The counts become the job's result: Browse's "Verify now" reads them to
    # tell "nothing found on the web" from "the AI was unavailable".
    rec = await _controller().run_web_verify_selected(p["ids"])
    return {"status": rec.status, "error": rec.error, "run_id": rec.run_id, **(rec.metrics or {})}


async def reclassify(p, job):
    await _controller().run_reclassify(limit=p.get("limit", 20))


# ── Other dashboard background work ──────────────────────────────────────────

async def profile_sources(p, job):
    """
    "Profile all sources": probe every registered web source once. No LLM, no
    GPU lock. Progress keeps the shape GET /sources/profiles/batch-status has
    always returned, so the Sources page reads it unchanged.
    """
    import httpx
    from processing import jobs
    from processing.site_profile_store import probe_and_store

    urls = p.get("urls") or []
    state = {"running": True, "total": len(urls), "done": 0, "failed": 0, "current_url": None,
             "started_at": datetime.utcnow().isoformat(), "finished_at": None}
    jobs.set_progress(job["id"], state)
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        for url in urls:
            state["current_url"] = url
            jobs.set_progress(job["id"], state)
            try:
                await probe_and_store(url, client=client)
            except Exception as exc:
                state["failed"] += 1
                logger.warning(f"[SiteProfile] batch probe failed for {url}: {exc}")
            state["done"] += 1
    state.update(running=False, current_url=None, finished_at=datetime.utcnow().isoformat())
    jobs.set_progress(job["id"], state)
    return {"done": state["done"], "failed": state["failed"]}


async def onepager_batch(p, job):
    """
    One-pagers for up to five startups from the database, one at a time under
    the GPU lock (api/routes/onepager.run_batch). Progress lives on the job, so
    a worker restart resumes the batch where it stopped instead of losing it.
    """
    from api.routes.onepager import run_batch
    from processing import jobs

    batch = job.get("progress") or p["batch"]
    await run_batch(batch, lambda b: jobs.set_progress(job["id"], b))
    counts = {}
    for item in batch["items"]:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return counts


async def ai_analysis(p, job):
    """The AI analysis /scout/add-startup used to run as a FastAPI background
    task — lost whenever the API restarted before it finished."""
    from reasoning.analyzer import enrich_startup_in_db

    async with _controller().gpu_mutex:
        await _in_thread(enrich_startup_in_db, p["startup_id"])


async def use_case_breakdown(p, job):
    """Ask HubDrive: the pasted request → needs and rules (processing/use_case.py)."""
    from processing import actor
    from processing.use_case import understand

    with actor.acting_as(p.get("by")):
        return await understand(p["use_case_id"])


async def use_case_analyse(p, job):
    """Ask HubDrive: search our database for each need and judge the fit.
    Progress is on the job so the page can show "12 of 60 judged"."""
    from processing import actor, jobs
    from processing.use_case import analyse

    with actor.acting_as(p.get("by")):
        return await analyse(p["use_case_id"],
                             progress=lambda pr: jobs.set_progress(job["id"], pr),
                             cancelled=lambda: bool(jobs.cancel_requested([job["id"]])))


async def use_case_web_plan(p, job):
    """Ask HubDrive U2: write the web queries for one need (local model) and
    check them. Nothing is sent here."""
    from processing import actor
    from processing.use_case_web import plan

    with actor.acting_as(p.get("by")):
        return await plan(p["use_case_id"], int(p["area"]))


async def use_case_web(p, job):
    """Ask HubDrive U2: send the checked queries, read the pages, judge the finds."""
    from processing import actor, jobs
    from processing.use_case_web import search

    with actor.acting_as(p.get("by")):
        return await search(p["use_case_id"], int(p["area"]), paid=bool(p.get("paid")),
                            progress=lambda pr: jobs.set_progress(job["id"], pr),
                            cancelled=lambda: bool(jobs.cancel_requested([job["id"]])))


async def contact_find(p, job):
    """Ask HubDrive U4: published role addresses for these startups."""
    from processing import actor, jobs
    from processing.contact_finder import find_for

    with actor.acting_as(p.get("by")):
        return await find_for(p["startup_ids"], progress=lambda pr: jobs.set_progress(job["id"], pr),
                              cancelled=lambda: bool(jobs.cancel_requested([job["id"]])))


# ── Nightly (queued by worker/schedule.py) ───────────────────────────────────

def _gmail_credentials_present() -> bool:
    # Fixed 13 Aug 2026: this used to check for the OLD OAuth
    # client-secret file (credentials/gmail_credentials.json), which
    # config/__init__.py's own gmail_credentials_path docstring
    # already documents as unused since the App Password migration
    # (Phase PM, 12 Aug). It only "worked" by coincidence — that
    # leftover file still happened to exist on disk. Deleting it as
    # apparent cleanup (a reasonable thing to do given it's
    # documented as unused) would have silently disabled the daily
    # Gmail top-up forever, even with valid App Password credentials
    # in .env. Now checks the credentials that actually gate
    # ingestion/gmail_auth.py's IMAP/SMTP login.
    from config import settings
    return bool(settings.gmail_address and settings.gmail_app_password)


async def gmail_topup(p, job):
    """
    Daily incremental Gmail check, independent of the twice-weekly full
    sweep, so newsletters arriving between sweeps don't wait days to be
    picked up. Cheap: only processes messages not already in the
    incremental-fetch state file. Silently skips if the App Password
    credentials are missing — not a blocker.
    """
    if not _gmail_credentials_present():
        logger.debug("[Gmail] GMAIL_ADDRESS/GMAIL_APP_PASSWORD not configured — skipping scheduled top-up")
        return {"skipped": "no Gmail credentials"}
    await _controller().run_newsletters_then_recheck(max_messages=50)


async def nightly_backup(p, job):
    """
    Nightly 00:30 (A0, autonomy plan): Postgres dump + Qdrant
    snapshots into backups/nightly/, 14 days kept. Runs before the
    01:00 resolver because auto-merge refuses to run without a fresh
    complete backup — see processing/backup.py. Unconditional: a
    backup is never the risky part.
    """
    from processing.backup import run_backup
    from processing.review_actions import record_resolver_run
    started = datetime.utcnow()
    stats = await _in_thread(run_backup)

    # Housekeeping that nothing else ever did. Merge snapshots hold a
    # whole deleted row as JSON and the change log gets a row per
    # field change; with unattended merging both grow every night for
    # ever. 90 days is far beyond a realistic undo; the log is kept a
    # year and bounded per record.
    def _prune():
        from database.connection import SessionLocal
        from processing.change_log import prune as prune_changes
        from processing.field_merge import prune_snapshots
        from datetime import timedelta
        from database.models import AuditEvent
        db = SessionLocal()
        try:
            out = {"snapshots_pruned": prune_snapshots(db, days=90),
                   "changes_pruned": prune_changes(db, keep_per_record=100, older_than_days=365)}
            # The trash keeps things 30 days (processing/trash.py).
            from processing.trash import purge_expired
            out["trash_purged"] = purge_expired(db)
            # Ask HubDrive's pasted texts are kept 90 days; the results stay.
            from processing.use_case import forget_old_texts
            out["usecase_texts_forgotten"] = forget_old_texts(db)
            # Who-did-what records (api/main.py) are kept two years.
            out["audit_pruned"] = db.query(AuditEvent).filter(
                AuditEvent.at < datetime.utcnow() - timedelta(days=730)).delete(synchronize_session=False)
            db.commit()
            return out
        finally:
            db.close()
    try:
        stats.update(await _in_thread(_prune))
    except Exception as exc:
        logger.warning(f"[Backup] housekeeping failed: {exc}")
    # The log files grew without limit (api.error.log reached 228 MB by
    # 24 Nov 2026): past 50 MB one is gzipped into logs/archive/ and emptied.
    try:
        from processing.log_privacy import rotate
        stats["logs_rotated"] = await _in_thread(rotate)
    except Exception as exc:
        logger.warning(f"[Backup] log rotation failed: {exc}")
    record_resolver_run("backup", stats, started)
    logger.info(f"[Backup] nightly: {stats}")
    return stats


async def review_resolve(p, job):
    """
    Nightly (Phase 2, plans/REVIEW_INBOX_AUTONOMY_PLAN.md): the local
    model judges pending field_update and possible_duplicate reviews
    and closes the reversible direction only — a confident "the
    stored value is right" or "these are different companies". It
    never overwrites a field or merges a record, at any confidence.

    Gated on settings.resolver_enabled (default OFF) — nothing runs
    unattended here until scripts/resolve_reviews.py has been run by
    hand and its output checked against real records. Runs BEFORE
    the 02:00 explain job so that job only spends GPU time on
    whatever the resolver left pending.
    """
    from config import settings
    if not settings.resolver_enabled:
        logger.debug("[Resolver] resolver_enabled is False — skipping scheduled run")
        return {"skipped": "resolver_enabled is off"}
    from processing.review_resolver import resolve_pending
    from processing.review_actions import record_resolver_run
    if settings.auto_merge_enabled:
        # Merge the mechanical identical-name pairs FIRST so the model
        # only spends GPU time on what a rule couldn't settle.
        # Refuses (and records why) if there is no fresh backup.
        from processing.auto_merge import auto_merge_pending
        t0 = datetime.utcnow()
        m = await _in_thread(lambda: auto_merge_pending(settings.auto_merge_nightly_limit, apply=True))
        m.pop("_pairs", None)
        record_resolver_run("auto_merge", m, t0)
        logger.info(f"[AutoMerge] nightly: {m}")

        # 7 Oct 2026: auto_merge_pending only sees pairs that already
        # HAVE a pending review — and most duplicates never got one, so
        # 173 identical-name groups (217 surplus records) piled up while
        # it reported "eligible: 0". Sweep the whole database with the
        # Deduplicate button's own rule: safe pairs merged (snapshot,
        # undoable), the unclear ones queued as duplicate reviews.
        from processing import dedup_run
        t1 = datetime.utcnow()
        sweep = await _in_thread(lambda: dedup_run.run(apply=True, include_review=True,
                                                       limit=settings.dedup_sweep_nightly_limit))
        sweep = {k: v for k, v in sweep.items()
                 if k in ("merged", "failed", "remaining", "staged_reviews", "near_count",
                          "merge_count", "blocked", "error", "busy")}
        record_resolver_run("dedup_sweep", sweep, t1)
        logger.info(f"[DedupSweep] nightly: {sweep}")
    started = datetime.utcnow()
    stats = await resolve_pending(limit=settings.resolver_nightly_limit, apply=True)
    record_resolver_run("resolve", stats, started)
    logger.info(f"[Resolver] nightly run: {stats}")
    return stats


async def review_research(p, job):
    """
    Nightly 01:30 (A3): the search-then-judge loop for the fields a
    description can't settle (city/website/funding stage/...). Same
    resolver_enabled gate and same reversible-only policy; hard-capped
    by resolver_max_searches, the only cost control that exists for
    Tavily. Also splits the lossless tags/founders union out of mixed
    reviews so the queue only holds real questions.
    """
    from config import settings
    if not settings.resolver_enabled:
        return {"skipped": "resolver_enabled is off"}
    from database.connection import SessionLocal
    from processing.list_field_drain import drain_mixed_list_fields
    from processing.review_actions import record_resolver_run
    from processing.review_researcher import research_pending

    def _drain():
        db = SessionLocal()
        try:
            return drain_mixed_list_fields(db, apply=True)
        finally:
            db.close()
    logger.info(f"[Resolver] list split: {await _in_thread(_drain)}")
    started = datetime.utcnow()
    stats = await research_pending(limit=settings.resolver_nightly_limit, apply=True)
    record_resolver_run("research", stats, started)
    logger.info(f"[Researcher] nightly run: {stats}")
    return stats


async def owner_digest(p, job):
    """
    Daily 07:00 (A5): what the nightly jobs did, and — through what is
    missing — whether they ran at all. No-ops unless
    settings.digest_recipients is set. See processing/digest.py.
    """
    from processing.digest import send_digest
    result = await _in_thread(send_digest)
    logger.info(f"[Digest] {result}")
    return result


async def llm_explain(p, job):
    """
    Nightly: the local 14B model writes a plain-language explanation for
    each pending duplicate/field-update review (never a verdict). Runs
    one at a time under the GPU mutex so it never fights ingestion.
    Degrades cleanly if Ollama is down.
    """
    from processing.review_explainer import explain_pending_reviews
    await explain_pending_reviews(limit=p.get("limit", 30))


async def legitimacy_check(p, job):
    """
    Nightly (27 Oct 2026): settle the names the "is it a startup?"
    check held — a second opinion, then a free web search, then the
    owner's Review Inbox (processing/legitimacy.py). Nothing is held
    unless legitimacy.mode is "enforce", so in report mode this finds
    no work.
    """
    from processing.legitimacy import check_held
    await check_held(limit=p.get("limit", 40))


async def inbox_agent(p, job):
    """The Review Inbox agent (processing/inbox_agent). params: {"apply",
    "limit", "per_type", "usd", "nightly"}. The nightly run (01:45) does
    nothing unless settings.agent_nightly_enabled, and spends at most
    settings.agent_nightly_usd. Each applying run is kept as a ResolverRun
    ("inbox_agent") for the "What ChatGPT did" card and the digest."""
    from datetime import datetime
    from config import settings
    from processing import jobs
    from processing.inbox_agent.run import run
    from processing.review_actions import record_resolver_run
    q = job.get("params") or {}
    nightly = bool(q.get("nightly"))
    if nightly and not settings.agent_nightly_enabled:
        return {"skipped": "the nightly ChatGPT agent is off (agent_nightly_enabled)"}
    usd = settings.agent_nightly_usd if nightly else q.get("usd")
    started = datetime.utcnow()
    out = await _in_thread(lambda: run(lambda prog: jobs.set_progress(job["id"], prog),
                                       apply=nightly or bool(q.get("apply")), limit=q.get("limit"),
                                       per_type=q.get("per_type"), usd_cap=usd))
    if (nightly or q.get("apply")) and not out.get("refused"):
        record_resolver_run("inbox_agent", {**out, "nightly": nightly}, started)
    return out


async def founding_years(p, job):
    """Find and prove founding years (processing/founding_year.py). params:
    {"limit", "reserve"}; nightly without params."""
    from config import settings
    from processing import jobs
    from processing.founding_year import run
    q = job.get("params") or {}
    return await _in_thread(lambda: run(
        lambda prog: jobs.set_progress(job["id"], prog),
        limit=int(q.get("limit") or settings.founding_year_nightly_limit), reserve=q.get("reserve"),
        stop=lambda: bool(jobs.cancel_requested([job["id"]]))))


async def full_check(p, job):
    """Every startup and likely duplicate on the company GPT
    (processing/full_check.py). params: {"apply": bool}."""
    from processing import jobs
    from processing.full_check import run
    apply = bool((job.get("params") or {}).get("apply"))
    return await _in_thread(lambda: run(lambda prog: jobs.set_progress(job["id"], prog), apply=apply))


async def review_cleanup(p, job):
    """The Review Inbox's "Clear up with ChatGPT" button (15 Dec 2026):
    every approved step on the company GPT, with progress
    (processing/review_cleanup.py)."""
    from processing import jobs
    from processing.review_cleanup import run
    return await run(lambda prog: jobs.set_progress(job["id"], prog))


async def standing_search(p, job):
    """Ask HubDrive U3: the day's new startups against every open use case.
    No model — ranking only. Recorded so the morning digest can say so."""
    from processing.review_actions import record_resolver_run
    from processing.use_case_board import standing_search as run

    started = datetime.utcnow()

    def _go():
        from database.connection import SessionLocal
        db = SessionLocal()
        try:
            return run(db)
        finally:
            db.close()
    stats = await _in_thread(_go)
    record_resolver_run("standing_search", stats, started)
    return stats


async def site_watch(p, job):
    """Ask HubDrive U5: weekly website check and news for watched startups."""
    from processing.review_actions import record_resolver_run
    from processing.site_watch import run

    started = datetime.utcnow()
    stats = await run(p.get("news_limit"))
    record_resolver_run("site_watch", stats, started)
    return stats


HANDLERS = {
    "rss": rss, "scrape": scrape, "scrape_accelerators": scrape_accelerators,
    "scrape_universities": scrape_universities, "newsletters": newsletters, "run_all": run_all,
    "targeted": targeted, "recheck": recheck, "web_verify": web_verify,
    "recheck_selected": recheck_selected, "web_verify_selected": web_verify_selected,
    "reclassify": reclassify, "profile_sources": profile_sources,
    "onepager_batch": onepager_batch, "ai_analysis": ai_analysis,
    "use_case_breakdown": use_case_breakdown, "use_case_analyse": use_case_analyse,
    "gmail_topup": gmail_topup, "nightly_backup": nightly_backup,
    "review_resolve": review_resolve, "review_research": review_research,
    "owner_digest": owner_digest, "llm_explain": llm_explain,
    "legitimacy_check": legitimacy_check,
    "use_case_web_plan": use_case_web_plan, "use_case_web": use_case_web, "contact_find": contact_find,
    "standing_search": standing_search, "site_watch": site_watch,
    "review_cleanup": review_cleanup,
    "full_check": full_check,
    "founding_years": founding_years,
    "inbox_agent": inbox_agent,
}
