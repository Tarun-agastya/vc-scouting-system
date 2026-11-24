"""
The job queue, the worker and the run history the API reads (Phase 3 of the
team rollout: API and worker split).

Every job here is tagged with the test suite's tag, so the live worker never
runs one and none of these tests ever claims a real job.
"""
import asyncio
from pathlib import Path
from uuid import uuid4

import pytest

from processing import jobs, run_status

TAG = f"{jobs.TEST_TAG}-queue"
ROOT = Path(__file__).resolve().parent.parent


def _run(coro):
    import asyncio as _asyncio
    if not _asyncio.iscoroutine(coro):
        return coro
    try:
        return asyncio.run(coro)
    finally:
        asyncio.set_event_loop(asyncio.new_event_loop())


def _run_id() -> str:
    return f"PYTEST-{uuid4().hex[:24]}"


# ── the queue ────────────────────────────────────────────────────────────────

def test_a_job_goes_queued_running_done():
    jid = jobs.enqueue("recheck", {"limit": 1}, requested_by=TAG)
    assert jobs.get(jid)["status"] == "queued"
    claimed = jobs.claim(requested_by=TAG)
    assert [j["id"] for j in claimed] == [jid]
    assert claimed[0]["status"] == "running" and claimed[0]["attempts"] == 1
    jobs.finish(jid, "done", result={"n": 1})
    job = jobs.get(jid)
    assert job["status"] == "done" and job["result"] == {"n": 1} and job["finished_at"]


def test_the_live_worker_never_sees_test_jobs():
    from database.connection import SessionLocal
    from database.models import Job

    jid = jobs.enqueue("recheck", requested_by=TAG)
    db = SessionLocal()
    try:
        visible = {str(j.id) for j in jobs._scope(db.query(Job), None).filter(Job.status == "queued")}
    finally:
        db.close()
    assert jid not in visible
    assert jid not in {j["id"] for j in jobs.unfinished()}


def test_an_unknown_kind_is_refused():
    with pytest.raises(ValueError):
        jobs.enqueue("no_such_kind", requested_by=TAG)


def test_the_schedule_does_not_stack_a_job_that_is_still_running():
    a = jobs.enqueue("recheck", requested_by=TAG, unique=True)
    assert jobs.enqueue("recheck", requested_by=TAG, unique=True) == a
    jobs.claim(requested_by=TAG)
    assert jobs.enqueue("recheck", requested_by=TAG, unique=True) == a
    jobs.finish(a, "done")
    assert jobs.enqueue("recheck", requested_by=TAG, unique=True) != a


def test_stop_cancels_a_queued_job_and_flags_a_running_one():
    queued = jobs.enqueue("recheck", requested_by=TAG)
    assert jobs.request_cancel(queued)
    assert jobs.get(queued)["status"] == "cancelled"

    running = jobs.enqueue("recheck", requested_by=TAG)
    jobs.claim(requested_by=TAG)
    assert jobs.request_cancel(running)
    assert jobs.get(running)["status"] == "running"
    assert jobs.cancel_requested([running, queued]) == {running}

    jobs.finish(running, "cancelled")
    assert not jobs.request_cancel(running)


def test_a_deploy_restart_requeues_without_counting_the_attempt():
    jid = jobs.enqueue("recheck", requested_by=TAG)
    jobs.claim(requested_by=TAG)
    assert jobs.requeue([jid]) == 1
    job = jobs.get(jid)
    assert job["status"] == "queued" and job["attempts"] == 0


def test_a_crash_is_retried_once_then_given_up():
    jid = jobs.enqueue("recheck", requested_by=TAG)
    jobs.claim(requested_by=TAG)
    assert jobs.recover_after_restart(requested_by=TAG) == {"requeued": 1, "failed": 0}
    jobs.claim(requested_by=TAG)
    assert jobs.recover_after_restart(requested_by=TAG) == {"requeued": 0, "failed": 1}
    job = jobs.get(jid)
    assert job["status"] == "failed" and "not retried" in job["error"]


def test_the_heartbeat_says_alive_then_dead(monkeypatch):
    from datetime import datetime, timedelta
    from database.connection import SessionLocal
    from database.models import WorkerHeartbeat

    monkeypatch.setattr(jobs, "WORKER_ID", "PYTEST-worker")
    jobs.beat(datetime.utcnow(), running_jobs=2)
    state = jobs.worker_state()
    assert state["alive"] and state["running_jobs"] == 2
    db = SessionLocal()
    try:
        db.get(WorkerHeartbeat, "PYTEST-worker").beat_at = datetime.utcnow() - timedelta(minutes=5)
        db.commit()
    finally:
        db.close()
    assert not jobs.worker_state()["alive"]


# ── the worker ───────────────────────────────────────────────────────────────

def test_the_worker_runs_a_job_and_links_its_runs(monkeypatch):
    from processing.scout_controller import ScoutController, current_job_id
    from worker import handlers
    from worker.main import Worker

    seen = {}

    async def fake(params, job):
        c = ScoutController()
        c.on_change = run_status.save_record
        rec = c._new_run("recheck", "PYTEST source", run_id=_run_id())
        seen.update(job_id=current_job_id.get(), run_id=rec.run_id)
        return {"ok": 1}
    monkeypatch.setitem(handlers.HANDLERS, "recheck", fake)
    jid = jobs.enqueue("recheck", requested_by=TAG)

    async def go():
        w = Worker(requested_by=TAG)
        w.tick()
        await asyncio.gather(*w.tasks.values())
    _run(go())

    job = jobs.get(jid)
    assert job["status"] == "done" and job["result"] == {"ok": 1}
    assert seen["job_id"] == jid
    assert run_status.job_of(seen["run_id"]) == jid


def test_a_failing_job_is_marked_failed_with_the_reason(monkeypatch):
    from worker import handlers
    from worker.main import Worker

    async def boom(params, job):
        raise ValueError("the model is down")
    monkeypatch.setitem(handlers.HANDLERS, "recheck", boom)
    jid = jobs.enqueue("recheck", requested_by=TAG)

    async def go():
        w = Worker(requested_by=TAG)
        w.tick()
        await asyncio.gather(*w.tasks.values())
    _run(go())
    job = jobs.get(jid)
    assert job["status"] == "failed" and "the model is down" in job["error"]


def test_stop_reaches_a_running_job(monkeypatch):
    from worker import handlers
    from worker.main import Worker

    async def slow(params, job):
        await asyncio.sleep(30)
    monkeypatch.setitem(handlers.HANDLERS, "recheck", slow)
    jid = jobs.enqueue("recheck", requested_by=TAG)

    async def go():
        w = Worker(requested_by=TAG)
        w.tick()
        await asyncio.sleep(0.2)
        jobs.request_cancel(jid)
        w.tick()
        await asyncio.wait_for(asyncio.gather(*w.tasks.values(), return_exceptions=True), 5)
    _run(go())
    assert jobs.get(jid)["status"] == "cancelled"


def test_stopping_the_worker_puts_its_job_back_in_the_queue(monkeypatch):
    from processing.scout_controller import scout_controller
    from worker import handlers
    from worker.main import Worker

    monkeypatch.setattr(scout_controller, "stop_reason", None)

    async def slow(params, job):
        await asyncio.sleep(30)
    monkeypatch.setitem(handlers.HANDLERS, "recheck", slow)
    jid = jobs.enqueue("recheck", requested_by=TAG)

    async def go():
        w = Worker(requested_by=TAG)
        w.tick()
        await asyncio.sleep(0.2)
        await w.stop()
    _run(go())
    job = jobs.get(jid)
    assert job["status"] == "queued" and job["attempts"] == 0


def test_a_run_cancelled_by_a_deploy_says_so(monkeypatch):
    from processing.scout_controller import ScoutController

    c = ScoutController()
    c.stop_reason = "The worker restarted — this job was queued again."

    async def preflight():
        return None
    monkeypatch.setattr(c, "_preflight", preflight)

    async def scenario():
        rec = c._new_run("recheck", "PYTEST")
        task = asyncio.ensure_future(c._execute(rec, lambda: asyncio.sleep(30)))
        await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return rec
    rec = _run(scenario())
    assert rec.status == "cancelled" and "queued again" in rec.error


# ── the run history the API reads ────────────────────────────────────────────

def test_status_has_the_shape_the_dashboard_always_read():
    from processing.scout_controller import ScoutController
    assert set(run_status.status()) == set(ScoutController().status())


def test_a_saved_run_comes_back_by_id_and_in_history():
    from processing.scout_controller import RunRecord

    payload = RunRecord(run_id=_run_id(), kind="recheck", source="PYTEST", status="running").to_dict()
    run_status.save(payload)
    assert run_status.status(run_id=payload["run_id"]) == {"run": payload}
    assert payload["run_id"] in {r["run_id"] for r in run_status.status()["history"]}


def test_runs_left_behind_by_a_dead_worker_are_closed():
    from processing.scout_controller import RunRecord

    payload = RunRecord(run_id=_run_id(), kind="recheck", source="PYTEST", status="running").to_dict()
    run_status.save(payload)
    assert run_status.mark_orphans(run_id_prefix="PYTEST") >= 1
    run = run_status.status(run_id=payload["run_id"])["run"]
    assert run["status"] == "failed" and "restarted" in run["error"] and run["ended_at"]


# ── the API only queues ──────────────────────────────────────────────────────

def test_no_api_code_runs_work_in_its_own_process():
    """The whole point of the split: nothing in api/ may start a sweep, a
    batch or a schedule inside the API process. Queue a job instead
    (processing/jobs.enqueue) and add its handler to worker/handlers.py."""
    for path in (ROOT / "api").rglob("*.py"):
        src = path.read_text(encoding="utf-8")
        for banned in ("create_task(", "BackgroundTasks", "AsyncIOScheduler", "ensure_future("):
            assert banned not in src, f"{path.relative_to(ROOT)} uses {banned}"


def test_every_kind_has_a_handler_and_every_handler_a_kind():
    from worker.handlers import HANDLERS
    assert set(HANDLERS) == set(jobs.KINDS)


def test_every_scheduled_job_is_a_known_kind():
    from worker.schedule import SCHEDULE
    assert {kind for _, kind, _, _ in SCHEDULE} <= set(jobs.KINDS)


@pytest.fixture
def queued(monkeypatch):
    """Capture what a route queues instead of queueing it for the live worker."""
    calls = []

    def fake(kind, params=None, **kw):
        calls.append((kind, params or {}))
        return f"job-{len(calls)}"
    monkeypatch.setattr(jobs, "enqueue", fake)
    return calls


def test_the_buttons_queue_jobs(queued):
    from api.routes import classification, ingestion, verification

    assert _run(ingestion.ingest_rss_feeds(ingestion.RSSIngestionRequest(max_entries=7)))["job_id"] == "job-1"
    _run(ingestion.run_full_ingestion())
    _run(verification.trigger_recheck(limit=3))
    _run(verification.trigger_recheck_selected(verification.SelectedIdsRequest(ids=["a", "b"])))
    _run(classification.trigger_reclassify(limit=4))
    assert queued == [("rss", {"max_entries": 7}), ("run_all", {}), ("recheck", {"limit": 3}),
                      ("recheck_selected", {"ids": ["a", "b"]}), ("reclassify", {"limit": 4})]


def test_a_targeted_run_with_an_unknown_source_is_refused_before_queueing(queued):
    from fastapi import HTTPException
    from api.routes import ingestion

    with pytest.raises(HTTPException) as e:
        _run(ingestion.ingest_targeted(ingestion.TargetedRequest(source_id="no-such-source")))
    assert e.value.status_code == 422 and queued == []


def test_a_targeted_run_can_be_polled_at_once(queued, monkeypatch):
    from api.routes import ingestion

    saved = []
    monkeypatch.setattr(run_status, "save", lambda payload, job_id=None: saved.append((payload, job_id)))
    out = _run(ingestion.ingest_targeted(ingestion.TargetedRequest(url="https://example.org")))
    assert queued[0][0] == "targeted" and queued[0][1]["run_id"] == out["run_id"]
    assert saved == [(dict(saved[0][0], run_id=out["run_id"], status="queued"), out["job_id"])]


def test_stop_with_nothing_running_says_so(monkeypatch):
    from fastapi import HTTPException
    from api.routes import ingestion

    monkeypatch.setattr(run_status, "current_run_id", lambda: None)
    with pytest.raises(HTTPException) as e:
        _run(ingestion.stop_ingestion())
    assert e.value.status_code == 409
