"""
processing/digest.py — pure text, no mail is ever sent from a test. The point
is that a quiet failure shows up as a line in this mail, so each way the
nightly chain can silently die must produce a visible problem.
"""
from datetime import datetime

import processing.backup as backup
from database.models import ResolverRun
from processing.digest import build_digest, send_digest


def test_a_missing_backup_is_a_problem_in_the_subject(db, monkeypatch):
    monkeypatch.setattr(backup, "latest_backup_age_hours", lambda: None)
    subject, body = build_digest(db)
    assert subject.startswith("⚠") and "NO COMPLETE BACKUP" in body


def test_a_stale_backup_is_a_problem(db, monkeypatch):
    monkeypatch.setattr(backup, "latest_backup_age_hours", lambda: 90.0)
    assert "90h old" in build_digest(db)[1]


def test_a_healthy_chain_says_all_ok(db, monkeypatch):
    from config import settings
    monkeypatch.setattr(backup, "latest_backup_age_hours", lambda: 6.5)
    monkeypatch.setattr(settings, "resolver_enabled", False)     # judged on its own merits below
    subject, body = build_digest(db)
    assert "NEEDS ATTENTION" not in body and "Backup: ok" in body


def test_resolver_on_but_silent_is_a_problem(db, monkeypatch):
    """The silent-death case: switched on, never ran. Silence must be loud."""
    from config import settings
    monkeypatch.setattr(backup, "latest_backup_age_hours", lambda: 5.0)
    monkeypatch.setattr(settings, "resolver_enabled", True)
    # No resolve run in the window: use an hours=0 window so nothing matches.
    assert "did not run" in build_digest(db, hours=0)[1]


def test_no_recipients_means_nothing_is_sent(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "digest_recipients", "")
    assert "skipped" in send_digest()


def test_a_failed_send_is_reported_not_raised(monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "digest_recipients", "nobody@example.invalid")

    def boom():
        raise RuntimeError("smtp down")
    monkeypatch.setattr("ingestion.gmail_auth.get_smtp_connection", boom)
    assert "error" in send_digest()


# ── Source health (14 Oct 2026: Sifted) ───────────────────────────────────────

def _entry(i):
    class E:
        title = f"Headline {i} about a startup raising money"
        link = f"https://blocked.example/a{i}"
    return E()


def test_a_feed_whose_articles_are_blocked_is_reported_not_silent(monkeypatch):
    from ingestion.rss_parser import RSSParser
    p = RSSParser()
    p._stats, p.last_health = {}, {}
    monkeypatch.setattr("ingestion.rss_parser.trafilatura.fetch_url", lambda url: None)   # 403 -> nothing
    for i in range(24):
        assert p._process_entry(_entry(i), "https://blocked.example/feed") == []
    health = p._assess_all()["https://blocked.example/feed"]
    assert health["entries"] == 24 and health["article_failed"] == 24 and health["text_ok"] == 0
    assert health["problem"] and "yields no startups" in health["problem"]


def test_a_healthy_feed_is_not_flagged(monkeypatch):
    from ingestion.rss_parser import RSSParser
    p = RSSParser()
    p._stats = {}
    monkeypatch.setattr("ingestion.rss_parser.trafilatura.fetch_url", lambda url: "<html>x</html>")
    monkeypatch.setattr("ingestion.rss_parser.trafilatura.extract", lambda d: "A full article about a startup. " * 20)
    monkeypatch.setattr(p, "_extract_startups", lambda *a, **k: [])
    for i in range(10):
        p._process_entry(_entry(i), "https://ok.example/feed")
    assert p._assess_all()["https://ok.example/feed"]["problem"] is None


def test_a_few_entries_are_too_few_to_judge():
    from ingestion.rss_parser import RSSParser
    p = RSSParser()
    assert p._assess({"entries": 3, "article_ok": 0, "article_failed": 3, "text_ok": 0}) is None


def test_the_digest_says_which_source_is_unreadable(db):
    from processing.digest import build_digest
    row = ResolverRun(kind="source_health", started_at=datetime.utcnow(), finished_at=datetime.utcnow(),
                      judged=0, auto_closed=0, left_pending=0, unavailable=0,
                      stats={"problems": {"https://pytest-blocked.example/feed": "articles blocked"}})
    db.add(row)
    db.commit()
    try:
        _, body = build_digest(db)
        assert "Source unreadable: https://pytest-blocked.example/feed" in body
    finally:
        db.delete(row)
        db.commit()


def _cloud(**over):
    base = {"enabled": True, "live": True, "over_budget": False, "last_error": None, "level": "ok",
            "spend": {"usd": 0.0, "budget_usd": 60.0},
            "month": {"calls": 100, "failed": 3, "chars_sent": 250_000, "names_masked": 41,
                      "refused_partner": 2, "stopped_budget": 0},
            "today": {"calls": 12},
            "tasks": [{"task": "judge_fit", "routed": True}, {"task": "extract_startups", "routed": False}]}
    base.update(over)
    return base


def test_company_gpt_is_silent_while_off_and_unused(db, monkeypatch):
    from reasoning import cloud_llm
    monkeypatch.setattr(cloud_llm, "status", lambda db: _cloud(enabled=False, month={**_cloud()["month"], "calls": 0}))
    assert "Company GPT" not in build_digest(db)[1]


def test_company_gpt_use_is_reported(db, monkeypatch):
    from reasoning import cloud_llm
    monkeypatch.setattr(backup, "latest_backup_age_hours", lambda: 5.0)
    monkeypatch.setattr(cloud_llm, "status", lambda db: _cloud())
    body = build_digest(db)[1]
    assert ("Company GPT this month: $0.00 of $60 (normal), 100 calls (12 today), 250k characters, 41 names replaced, "
            "2 kept local because they named a partner, 3 answered locally instead (3% failed). "
            "Jobs on: judge_fit.") in body
    assert "Company GPT" not in body.split("\n\n")[0] or "NEEDS ATTENTION" not in body


def test_company_gpt_limit_and_failures_are_problems(db, monkeypatch):
    from reasoning import cloud_llm
    monkeypatch.setattr(cloud_llm, "status", lambda db: _cloud(
        over_budget=True, level="pause", last_error={"error": "TimeoutError"},
        month={**_cloud()["month"], "failed": 40}))
    subject, body = build_digest(db)
    assert subject.startswith("⚠")
    assert "Company GPT budget used up" in body and "failed on 40% of calls this month (last: TimeoutError)" in body
