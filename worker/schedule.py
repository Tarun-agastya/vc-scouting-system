"""
The nightly and weekly schedule. Lived in api/main.py until the API/worker
split (Phase 3, Nov 2026); the times and their reasons are unchanged. Each
entry now only QUEUES a job (processing/jobs.enqueue) — the worker's queue
loop runs it, so a scheduled run shows up in the queue like a button press.

ui/static/js/views/ingestion.js mirrors these times for its "next run"
countdown; change both together.
"""
import logging

logger = logging.getLogger(__name__)

# (schedule id, job kind, params, cron fields) — the reason sits above each.
SCHEDULE = [
    # Full sweep: Monday + Thursday at 05:00 (twice a week, per the 25 June
    # requirements). Off-hours so it never competes with anyone using the
    # dashboard/agent during the day.
    ("full_sweep", "run_all", {}, {"day_of_week": "mon,thu", "hour": 5, "minute": 0}),
    # Gmail top-up: daily at 13:00, offset from the 05:00 full sweep so it
    # never fires at the same moment on Mon/Thu.
    ("gmail_topup", "gmail_topup", {}, {"hour": 13, "minute": 0}),
    ("nightly_backup", "nightly_backup", {}, {"hour": 0, "minute": 30}),
    # Review resolver: nightly at 01:00, ahead of the 02:00 explain job —
    # see worker/handlers.review_resolve. No-ops unless
    # settings.resolver_enabled is True.
    ("review_resolve", "review_resolve", {}, {"hour": 1, "minute": 0}),
    ("review_research", "review_research", {}, {"hour": 1, "minute": 30}),
    # Review Inbox agent (plans/AGENTIC_INBOX_PLAN.md A4): after the resolver
    # and research, on what they left; off unless agent_nightly_enabled,
    # at most agent_nightly_usd a night.
    ("inbox_agent_nightly", "inbox_agent", {"nightly": True}, {"hour": 1, "minute": 45}),
    ("owner_digest", "owner_digest", {}, {"hour": 7, "minute": 0}),
    # LLM review explanations: nightly at 02:00 (quiet hours, no sweep then).
    ("llm_explain", "llm_explain", {"limit": 30}, {"hour": 2, "minute": 0}),
    # "Is it a startup?" — settle held names at 02:30, between the
    # explainer and the recheck (the GPU mutex queues them anyway).
    ("legitimacy_check", "legitimacy_check", {"limit": 40}, {"hour": 2, "minute": 30}),
    # Verification recheck (Phase H-3): nightly at 03:00, after the 02:00
    # explain job so the two nightly LLM jobs don't overlap. limit=80 (raised
    # from 30, 28 Jul): headroom so a month of unattended Mon/Thu sweeps can't
    # outpace the nightly drain and let the unverified backlog quietly grow.
    ("verification_recheck", "recheck", {"limit": 80}, {"hour": 3, "minute": 0}),
    # Web verification (Phase W): nightly at 04:00, after recheck so the
    # no-source-excerpt backlog (which recheck can't touch) also drains on its
    # own. limit=20 — a search call leaves the machine per record (the one
    # accepted exception to the local-only inference invariant).
    ("web_verify", "web_verify", {"limit": 20}, {"hour": 4, "minute": 0}),
    # Founding years (22 Dec 2026): newest and missing first, 30 a night
    # (settings.founding_year_nightly_limit), only on free search credits.
    ("founding_years", "founding_years", {}, {"hour": 4, "minute": 15}),
    # Reclassification safety net (Phase V-2): nightly at 04:30, after
    # web-verify. New records are classified inline at ingest; this only
    # catches the rare record whose inline classification failed.
    ("reclassify", "reclassify", {"limit": 20}, {"hour": 4, "minute": 30}),
    # Ask HubDrive U3: the day's new startups against every open use case,
    # at 06:30 — after a Mon/Thu sweep has had time to store its finds, and
    # before the 07:00 digest reports it. Ranking only, no model.
    ("standing_search", "standing_search", {}, {"hour": 6, "minute": 30}),
    # Ask HubDrive U5: websites and news of watched startups, Saturday 06:00
    # (weekly; no sweep, no nightly model job at that hour).
    ("site_watch", "site_watch", {}, {"day_of_week": "sat", "hour": 6, "minute": 0}),
]


def _enqueuer(kind: str, params: dict):
    def fire():
        from processing import jobs
        try:
            # unique: a nightly job still running from last time is not stacked.
            jobs.enqueue(kind, dict(params), requested_by="scheduler", unique=True)
        except Exception as exc:
            logger.error(f"[Scheduler] could not queue {kind}: {exc}")
    return fire


def start():
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from apscheduler.triggers.cron import CronTrigger

    # APScheduler's defaults are misfire_grace_time=1s and no coalescing:
    # an event-loop stall (a long blocking call, a GC pause, the machine
    # waking from sleep) at 01:00 made the job "misfire" and it was
    # skipped for the WHOLE NIGHT, silently. An hour of grace lets a late
    # run still happen; coalesce collapses a pile of missed runs into one.
    scheduler = AsyncIOScheduler(job_defaults={
        "misfire_grace_time": 3600, "coalesce": True, "max_instances": 1})
    for job_id, kind, params, cron in SCHEDULE:
        scheduler.add_job(func=_enqueuer(kind, params), trigger=CronTrigger(**cron),
                          id=job_id, name=job_id, replace_existing=True)
    scheduler.start()
    logger.info(
        "Schedule started (backup 00:30, review resolver 01:00 + research 01:30 [off unless "
        "resolver_enabled], ChatGPT inbox agent 01:45 [off unless agent_nightly_enabled], explanations 02:00, is-it-a-startup 02:30, recheck 03:00, "
        "web verification 04:00, founding years 04:15, reclassify 04:30, full sweep Mon+Thu 05:00, use-case search 06:30, "
        "digest 07:00, website watch Sat 06:00, "
        "Gmail top-up 13:00). The press monitor is a separate launchd service "
        "(com.gthub.pressmonitor) — not part of this schedule."
    )
    return scheduler
