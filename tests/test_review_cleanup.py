"""
"Clear up with ChatGPT" (processing/review_cleanup.py, owner 15 Dec 2026).
Nothing here reaches the company GPT or the live worker: the job queue is a
fake and the steps are stubs.
"""
import asyncio

import pytest


@pytest.fixture
def client(monkeypatch):
    from fastapi.testclient import TestClient
    from api.main import app
    from processing import jobs

    queued = []
    # Never queue for the live worker: it would really clear the inbox.
    monkeypatch.setattr(jobs, "enqueue", lambda kind, params=None, **kw: queued.append((kind, params)) or "pytest-job")
    monkeypatch.setattr(jobs, "unfinished", lambda kind=None, requested_by=None: [])
    monkeypatch.setattr(jobs, "latest", lambda kind: None)
    c = TestClient(app, base_url="http://127.0.0.1:8000")
    c.queued = queued
    return c


def _gpt(monkeypatch, on: bool):
    from reasoning import cloud_llm
    monkeypatch.setattr(cloud_llm, "routed", lambda task, **kw: on)


def test_it_is_a_worker_job():
    from processing import jobs
    from worker.handlers import HANDLERS
    assert "review_cleanup" in jobs.KINDS and "review_cleanup" in HANDLERS


def test_without_the_company_gpt_it_refuses_and_never_falls_back_to_local(monkeypatch):
    from processing import review_cleanup
    import processing.review_resolver as rr
    _gpt(monkeypatch, False)
    monkeypatch.setattr(rr, "apply_stored", lambda **kw: pytest.fail("ran a step with the GPT off"))
    out = asyncio.run(review_cleanup.run())
    assert "refused" in out and "company GPT" in out["refused"]


def test_the_steps_run_in_order_and_report_progress(monkeypatch):
    from processing import review_cleanup
    import processing.auto_merge as am
    import processing.list_field_drain as lfd
    import processing.review_researcher as res
    import processing.review_resolver as rr
    from config import settings
    _gpt(monkeypatch, True)
    ran, seen_cap = [], []
    counts = iter([{"field_update": 10, "possible_duplicate": 4}, {"field_update": 3}])
    monkeypatch.setattr(review_cleanup, "pending_counts", lambda db: next(counts))
    monkeypatch.setattr(rr, "apply_stored", lambda **kw: ran.append("tidy") or {"closed": 1})

    async def judge(**kw):
        ran.append("judge")
        return {"closed": 2, "pairs": [1, 2]}

    async def research(**kw):
        ran.append("research")
        seen_cap.append(settings.resolver_max_searches)
        return {"auto_applied": 1}
    monkeypatch.setattr(rr, "resolve_pending", judge)
    monkeypatch.setattr(am, "auto_merge_pending", lambda n, apply: ran.append("merge") or {"merged": 3, "_pairs": []})
    monkeypatch.setattr(lfd, "drain_mixed_list_fields", lambda db, apply: ran.append("split") or {"split": 0})
    monkeypatch.setattr(res, "research_pending", research)
    monkeypatch.setattr(review_cleanup, "_check_startups", lambda: ran.append("startup") or {"rejected": 1})
    monkeypatch.setattr(review_cleanup, "_agent", lambda progress: ran.append("agent") or {"done": 4})
    import processing.review_actions as ra
    monkeypatch.setattr(ra, "record_resolver_run", lambda *a, **kw: None)
    cap_before = settings.resolver_max_searches

    progress = []
    out = asyncio.run(review_cleanup.run(progress.append, research_searches=7))
    assert ran == ["tidy", "judge", "merge", "split", "research", "startup", "agent"]
    assert out["closed"] == 11 and out["steps"]["merge"] == {"merged": 3}
    assert out["steps"]["judge"] == {"closed": 2}, "lists of pairs stay out of the stored result"
    assert seen_cap == [7] and settings.resolver_max_searches == cap_before, "the search cap is put back"
    assert out["steps"]["agent"] == {"done": 4}
    assert progress[-1]["step"] == 7 and progress[-1]["of"] == 7


def test_only_an_admin_can_start_it_and_only_with_the_gpt_on(client, monkeypatch):
    _gpt(monkeypatch, True)
    member = {"X-Pytest-User": "pytest-member@example.invalid"}
    assert client.post("/reviews/cleanup", headers=member).status_code == 403
    assert client.queued == []

    _gpt(monkeypatch, False)
    r = client.post("/reviews/cleanup")
    assert r.status_code == 409 and "company GPT" in r.json()["detail"]
    assert client.queued == []

    _gpt(monkeypatch, True)
    assert client.post("/reviews/cleanup").json()["status"] == "queued"
    assert client.queued == [("review_cleanup", {})]
    st = client.get("/reviews/cleanup").json()
    assert st["ready"] is True and isinstance(st["pending"], dict)


def test_never_two_at_once(client, monkeypatch):
    from processing import jobs
    _gpt(monkeypatch, True)
    monkeypatch.setattr(jobs, "unfinished", lambda kind=None, requested_by=None: [{"id": "x"}])
    r = client.post("/reviews/cleanup")
    assert r.status_code == 409 and "already running" in r.json()["detail"]
    assert client.queued == []
