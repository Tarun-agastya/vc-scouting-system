"""
Daily owner digest (A5 of the autonomy plan).

An unattended system that decides things needs to tell someone what it
decided, and — more importantly — needs its SILENCE to mean something. The
press digest is a different feature for different people (see
press_monitor/README.md); it is deliberately isolated from the scouting
database and is not a heartbeat. So this is sent from the API process itself,
which already owns the database and the mail credentials.

It always reports the things that make a quiet failure visible: whether last
night's backup exists and is fresh, whether the resolver actually ran when it
is switched on, and whether anything was skipped or blocked. A day with no
email is itself the alarm.

Off by default: `settings.digest_recipients` is empty, and nothing is sent
until someone sets an address. Never defaults to any existing recipient list.
"""
import logging
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


def build_digest(db, hours: int = 26) -> tuple:
    """(subject, plain-text body) for the last `hours`. Pure: no sending."""
    from sqlalchemy import func

    from config import settings
    from database.models import DuplicateReview, MergeSnapshot, ResolverRun
    from processing.auto_merge import MAX_BACKUP_AGE_HOURS
    from processing.backup import latest_backup_age_hours
    from processing.trust import autonomy_report

    since = datetime.utcnow() - timedelta(hours=hours)
    problems, lines = [], []

    # ── backup: the precondition for every destructive step ────────────────
    age = latest_backup_age_hours()
    last_backup = (db.query(ResolverRun).filter(ResolverRun.kind == "backup")
                   .order_by(ResolverRun.started_at.desc()).first())
    if age is None:
        problems.append("NO COMPLETE BACKUP EXISTS — auto-merge is blocked.")
    elif age > MAX_BACKUP_AGE_HOURS:
        problems.append(f"Latest backup is {age:.0f}h old (limit {MAX_BACKUP_AGE_HOURS}h) — auto-merge is blocked.")
    else:
        lines.append(f"Backup: ok, {age:.1f}h old.")
    if last_backup and last_backup.error:
        problems.append(f"Last backup run failed: {last_backup.error}")

    # ── what ran ───────────────────────────────────────────────────────────
    runs = (db.query(ResolverRun).filter(ResolverRun.started_at >= since)
            .order_by(ResolverRun.started_at).all())
    by_kind = {}
    for r in runs:
        by_kind.setdefault(r.kind, []).append(r)

    if settings.resolver_enabled and "resolve" not in by_kind:
        problems.append("The review resolver is ON but did not run in this window.")
    for r in by_kind.get("resolve", []):
        lines.append(f"Resolver: judged {r.judged}, closed {r.auto_closed} "
                     f"(+{(r.stats or {}).get('auto_applied', 0)} applied on earned fields), "
                     f"{r.left_pending} left for you, {r.unavailable} skipped.")
        if r.error:
            problems.append(f"Resolver stopped early: {r.error}")
        if r.unavailable and not r.judged:
            problems.append("Resolver could not reach the model — nothing was judged.")
    for r in by_kind.get("research", []):
        lines.append(f"Research: {r.judged} judged, {r.searches_used or 0} searches, "
                     f"{r.auto_closed} closed.")

    # Sources that fetch but yield nothing: a feed whose article pages are
    # blocked looks exactly like a quiet week (Sifted, Aug-Oct 2026).
    for r in by_kind.get("source_health", []):
        for feed, why in ((r.stats or {}).get("problems") or {}).items():
            line = f"Source unreadable: {feed} — {why}"
            if line not in problems:
                problems.append(line)

    # Ask HubDrive: the nightly use-case search and the weekly website watch.
    for r in by_kind.get("standing_search", []):
        st = r.stats or {}
        if st.get("added"):
            lines.append(f"Use cases: {st['added']} new startup(s) close to an open use case's needs "
                         f"— marked New on its board.")
    for r in by_kind.get("site_watch", []):
        st = r.stats or {}
        line = (f"Website watch: {st.get('watched', 0)} watched, {st.get('dead', 0)} dead "
                f"({st.get('newly_dead', 0)} new), {st.get('news_new', 0)} news item(s).")
        lines.append(line)
        if st.get("newly_dead"):
            problems.append("Website went dead: " + ", ".join((st.get("dead_names") or [])[:8]))

    # ── the ChatGPT inbox agent: what it did, 5 to spot-check, paused kinds ──
    for r in by_kind.get("inbox_agent", []):
        st = r.stats or {}
        lines.append(f"ChatGPT inbox agent{' (nightly)' if st.get('nightly') else ''}: "
                     f"{st.get('done', 0)} settled, {st.get('left', 0)} left for you, ${st.get('usd', 0)}.")
        if st.get("failed"):
            problems.append(f"ChatGPT inbox agent: {st['failed']} question(s) failed — see the run's report.")
    try:
        import random
        from database.models import AgentAction
        from processing.inbox_agent.ledger import LABELS, kind_stats
        done = (db.query(AgentAction).filter(AgentAction.at >= since, AgentAction.kind != "resume",
                                             AgentAction.undone_at.is_(None)).all())
        if done:
            lines.append(f"Spot-check {min(5, len(done))} of ChatGPT's {len(done)} action(s) "
                         f"(Undo in the Review Inbox, 'What ChatGPT did'):")
            for a in random.sample(done, min(5, len(done))):
                lines.append(f"    - {a.startup_name}: {a.summary}" + (f" — proof {a.proof_url}" if a.proof_url else ""))
        for kind, st in kind_stats(db).items():
            if st["stopped"]:
                problems.append(f"ChatGPT stopped '{LABELS[kind]}': people undid {st['undone']} of the last "
                                f"{st['counted']} — turn it back on in the Review Inbox once checked.")
    except Exception as exc:
        problems.append(f"ChatGPT agent actions could not be read ({type(exc).__name__}).")

    merges = by_kind.get("auto_merge", [])
    for r in merges:
        st = r.stats or {}
        if st.get("blocked"):
            problems.append(f"Auto-merge blocked: {st['blocked']}")
        else:
            lines.append(f"Auto-merge: {st.get('merged', 0)} merged, {st.get('failed', 0)} failed, "
                         f"{st.get('moot', 0)} duplicate reviews closed as moot.")
    recent = db.query(MergeSnapshot).filter(MergeSnapshot.created_at >= since,
                                            MergeSnapshot.undone_at.is_(None)).count()
    if recent:
        lines.append(f"{recent} merge(s) can still be undone from the Review Inbox (Recent merges).")

    # ── the company GPT (reasoning/cloud_llm.py, C5): what left the Mac ─────
    try:
        from reasoning import cloud_llm
        cl = cloud_llm.status(db)
    except Exception as exc:
        cl = None
        problems.append(f"Company GPT status could not be read ({type(exc).__name__}).")
    if cl and (cl["enabled"] or cl["month"]["calls"]):
        m = cl["month"]
        jobs = [t["task"] for t in cl["tasks"] if t["routed"]]
        fell_back = m["failed"] + m["stopped_budget"]
        share = f"{round(100 * m['failed'] / m['calls'])}%" if m["calls"] else "0%"
        sp = cl.get("spend") or {}
        spent = "?" if sp.get("usd") is None else f"${sp['usd']:.2f}"
        mode = {"ok": "normal", "downgrade": "saving mode, all jobs on the fast model",
                "pause": "budget used up, background paused"}.get(cl.get("level"), "?")
        lines.append(f"Company GPT this month: {spent} of ${sp.get('budget_usd', 0):.0f} ({mode}), "
                     f"{m['calls']} calls ({cl['today']['calls']} today), "
                     f"{m['chars_sent'] // 1000}k characters, {m['names_masked']} names replaced, "
                     f"{m['refused_partner']} kept local because they named a partner, "
                     f"{fell_back} answered locally instead ({share} failed). "
                     f"Jobs on: {', '.join(jobs) or 'none'}.")
        if cl.get("level") == "pause":
            problems.append("Company GPT budget used up — background jobs are paused until the 1st.")
        elif cl.get("level") == "downgrade":
            problems.append("Company GPT at 80% of the monthly budget — judgement jobs run on the fast model.")
        if m["calls"] >= 20 and m["failed"] / m["calls"] > 0.2:
            problems.append(f"Company GPT failed on {share} of calls this month"
                            + (f" (last: {cl['last_error']['error']})." if cl.get("last_error") else "."))

    # ── the queue and the trust ledger ─────────────────────────────────────
    pending = dict(db.query(DuplicateReview.review_type, func.count())
                   .filter(DuplicateReview.status == "pending")
                   .group_by(DuplicateReview.review_type).all())
    try:
        from processing.founding_year import coverage
        c = coverage(db)
        lines.append(f"Founding years: {c['with_year']} of {c['total']} startups have one "
                     f"({c['proven'] + c['manual']} proven, {c['conflict']} where sources disagree, "
                     f"{c['too_old_proven']} proven older than {c['max_age_years']} years).")
    except Exception as exc:
        db.rollback()
        logger.warning(f"[Digest] founding years skipped: {type(exc).__name__}")
    lines.append("Pending for you: " + (", ".join(f"{n} {t}" for t, n in pending.items()) or "nothing") + ".")

    earned = [f["field"] for f in autonomy_report(db) if f["earned"]]
    lines.append("Auto-applying overwrites on: " + (", ".join(earned) if earned else
                 f"no field yet (needs {settings.trust_min_decisions} human decisions "
                 f"at >={round(settings.trust_min_agreement * 100)}% agreement)") + ".")

    subject = ("⚠ " if problems else "") + "Scouting nightly: " + (
        f"{len(problems)} problem(s)" if problems else "all ok")
    body = ""
    if problems:
        body += "NEEDS ATTENTION\n" + "\n".join(f"  ! {p}" for p in problems) + "\n\n"
    body += "\n".join(lines)
    body += "\n\nDashboard: http://localhost:8000/dashboard/#/reviews"
    return subject, body


def send_digest() -> dict:
    """Send tonight's digest. Never raises; a failure is returned, and logged."""
    from config import settings
    from database.connection import SessionLocal

    recipients = [r.strip() for r in (settings.digest_recipients or "").split(",") if r.strip()]
    if not recipients:
        return {"skipped": "digest_recipients is empty"}

    db = SessionLocal()
    try:
        subject, body = build_digest(db)
    finally:
        db.close()

    try:
        from email.mime.text import MIMEText

        from ingestion.gmail_auth import get_smtp_connection

        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"], msg["From"], msg["To"] = subject, settings.gmail_address, ", ".join(recipients)
        conn = get_smtp_connection()
        try:
            conn.sendmail(settings.gmail_address, recipients, msg.as_string())
        finally:
            conn.quit()
        return {"sent": len(recipients), "subject": subject}
    except Exception as exc:
        logger.error(f"[Digest] send failed: {type(exc).__name__}: {exc}")
        return {"error": f"{type(exc).__name__}: {exc}"}
