"""
Shared pytest fixtures.

These are INTEGRATION tests: they run against the live Postgres + Qdrant + Ollama
(embeddings) so they exercise the real wiring, not mocks. All test data is
namespaced with the "PYTEST" prefix and removed before AND after every test, so
the 91 real startups are never touched.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The GPU lock is shared with the live API and worker through Postgres
# (processing/gpu_lock.py). In-process only here, so no test ever waits behind
# a real sweep; tests/test_gpu_lock.py builds its own shared lock on its own key.
os.environ["HUBDRIVE_GPU_LOCK"] = "local"
# The one-pager tool reads the company GPT's settings itself (templates/
# one_pager/cloud.py, environment first, then .env): switched off for every
# test, so no test can reach the real service whatever .env says.
os.environ["CLOUD_LLM_ENABLED"] = "false"
os.environ["LLM_MODE"] = "hybrid"          # tests pick their mode themselves

import pytest

PREFIX = "PYTEST"


def _purge():
    """Delete every PYTEST-namespaced startup + its dependent review/suppression
    /change-log rows + Qdrant points. Safe: only touches PYTEST-prefixed data."""
    from database.connection import SessionLocal
    from database.models import (DecisionAudit, DuplicateReview, ExcludedEntity, FieldChange, Job,
                                 PipelineRun, RejectedCandidate, Startup, SuppressedMatch,
                                 WorkerHeartbeat)
    from vector_db.qdrant_store import qdrant_store

    db = SessionLocal()
    try:
        ids = [s.id for s in db.query(Startup).filter(Startup.name.like(f"{PREFIX}%")).all()]
        # reviews referencing those startups, or named with the prefix
        db.query(DuplicateReview).filter(
            (DuplicateReview.master_name.like(f"{PREFIX}%")) |
            (DuplicateReview.incoming_name.like(f"{PREFIX}%")) |
            (DuplicateReview.master_id.in_(ids)) |
            (DuplicateReview.incoming_id.in_(ids))
        ).delete(synchronize_session=False)
        db.query(SuppressedMatch).filter(
            (SuppressedMatch.master_id.in_(ids)) | (SuppressedMatch.other_id.in_(ids))
        ).delete(synchronize_session=False)
        # Change-log rows too (added 29 Sep). Ids here are derived from
        # name+website (deterministic uuid5), so a test that re-creates the
        # same PYTEST company gets the SAME id — and without this, history
        # rows from previous runs accumulated under it. That made a test
        # asserting "this field changed once" pass alone and fail in the
        # full suite, and quietly leaked test rows into a real audit table.
        db.query(FieldChange).filter(FieldChange.startup_id.in_(ids)).delete(
            synchronize_session=False)
        # Block-list entries a test created (processing/exclusions.py) — left
        # alone they would block the same PYTEST name in every later run.
        db.query(ExcludedEntity).filter(ExcludedEntity.name.like(f"{PREFIX}%")).delete(
            synchronize_session=False)
        # Names the "is it a startup?" check kept out (processing/legitimacy.py).
        db.query(RejectedCandidate).filter(RejectedCandidate.name.like(f"{PREFIX}%")).delete(
            synchronize_session=False)
        # The inbox agent's action list (processing/inbox_agent/ledger.py),
        # including a test's "turned back on by PYTEST" row, which would
        # otherwise reset the live self-stop count.
        from database.models import AgentAction
        db.query(AgentAction).filter(AgentAction.startup_name.like(f"%{PREFIX}%")).delete(
            synchronize_session=False)
        # The trust ledger (A4) is written by a flush hook on ANY review a
        # person resolves — test reviews included — under the same
        # deterministic ids. Left alone, test decisions accumulate in the real
        # ledger and would count toward a field earning auto-apply.
        db.query(DecisionAudit).filter(DecisionAudit.master_id.in_(ids)).delete(
            synchronize_session=False)
        for sid in ids:
            db.query(Startup).filter(Startup.id == sid).delete(synchronize_session=False)
        # The job queue's test rows (processing/jobs.TEST_TAG). The live worker
        # never runs these, but they must not pile up in the real queue.
        db.query(Job).filter(Job.requested_by.like(f"{PREFIX}%")).delete(synchronize_session=False)
        db.query(PipelineRun).filter(PipelineRun.run_id.like(f"{PREFIX}%")).delete(
            synchronize_session=False)
        db.query(WorkerHeartbeat).filter(WorkerHeartbeat.worker_id.like(f"{PREFIX}%")).delete(
            synchronize_session=False)
        db.commit()
        for sid in ids:
            try:
                qdrant_store.delete_startup(str(sid))
            except Exception:
                pass
        # Who-did-what rows from tests/test_team_access.py's pytest-* users.
        # Its own statement: the table appears only once the API has started
        # after 24 Nov 2026, and a missing table must not fail every test.
        try:
            from database.models import AuditEvent
            db.query(AuditEvent).filter(AuditEvent.user_name.like("pytest%")).delete(
                synchronize_session=False)
            db.commit()
        except Exception:
            db.rollback()
        # Trash entries and Activity "seen" marks from tests/test_trash.py.
        try:
            from database.models import ActivitySeen, TrashItem
            db.query(TrashItem).filter(TrashItem.name.like(f"{PREFIX}%") | TrashItem.name.like("pytest%")).delete(
                synchronize_session=False)
            db.query(ActivitySeen).filter(ActivitySeen.user_name.like("pytest%")).delete(
                synchronize_session=False)
            db.commit()
        except Exception:
            db.rollback()
        # People and sign-ins from tests/test_sign_in.py (pytest-…@example.invalid).
        try:
            from database.models import Person
            db.query(Person).filter(Person.email.like("pytest%")).delete(synchronize_session=False)
            db.commit()
        except Exception:
            db.rollback()
        # Ask HubDrive requests from tests/test_use_case.py (titled PYTEST …).
        try:
            from database.models import CandidateEvent, UseCase, UseCaseCandidate
            ids = [i for (i,) in db.query(UseCase.id).filter(UseCase.title.like(f"{PREFIX}%")).all()]
            if ids:
                for model in (UseCaseCandidate, CandidateEvent):
                    db.query(model).filter(model.use_case_id.in_(ids)).delete(synchronize_session=False)
                db.query(UseCase).filter(UseCase.id.in_(ids)).delete(synchronize_session=False)
            db.commit()
        except Exception:
            db.rollback()
    finally:
        db.close()


@pytest.fixture(autouse=True)
def _company_gpt_never_reached(monkeypatch):
    """The real .env may hold the company GPT's address and key (Dec 2026).
    No test may ever reach it: every test starts with it switched off, with
    no address, no key and no jobs. Tests that exercise the cloud path switch
    it on themselves, against a fake service (cloud.invalid)."""
    from config import settings
    monkeypatch.setattr(settings, "cloud_llm_enabled", False)
    monkeypatch.setattr(settings, "cloud_llm_base_url", "")
    monkeypatch.setattr(settings, "cloud_llm_api_key", None)
    monkeypatch.setattr(settings, "cloud_llm_tasks", "")
    monkeypatch.setattr(settings, "llm_mode", "hybrid")


@pytest.fixture(autouse=True)
def clean_around():
    """Purge PYTEST data before and after each test."""
    _purge()
    yield
    _purge()


@pytest.fixture
def db():
    from database.connection import SessionLocal
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def make():
    """
    Factory: upsert a PYTEST startup and return (record_id, status).
    Auto-prefixes the name so cleanup catches it. Usage:
        rid, status = make(name="Alpha", website="alpha.com", city="Munich")
    """
    from processing.storage import upsert_startup

    def _make(name, source="pytest", source_url=None, **fields):
        payload = {"name": f"{PREFIX} {name}", **fields}
        url = source_url or f"https://pytest/{name}".replace(" ", "_")
        return upsert_startup(payload, source=source, source_url=url,
                              published_date=fields.get("published_date"))
    return _make



@pytest.fixture(autouse=True)
def _deletions_never_hit_the_real_backup_folder(tmp_path, monkeypatch):
    """processing/exclusions.py appends a copy of every deleted record to
    backups/deletions/. A test that deletes (even a PYTEST record) must write
    that copy to a temp dir, never into the real folder."""
    from processing import exclusions
    monkeypatch.setattr(exclusions, "EXPORT_DIR", tmp_path / "deletions")


# Everyone signs in since Dec 2026 (api/identity.py). Tests that drive the
# app act as a signed-in admin named "owner" unless they are marked
# real_sign_in — tests/test_sign_in.py and tests/test_team_access.py, which
# test signing in itself. Only here, never in the app: the app has no way
# in without a sign-in.
TEST_USER_NAME = "owner"


@pytest.fixture(autouse=True)
def _signed_in(request, monkeypatch):
    if request.node.get_closest_marker("real_sign_in"):
        yield
        return
    from api import identity
    admin = identity.User(TEST_USER_NAME, "admin", "password")

    def as_tested(req):
        # A test speaks as a colleague with the header X-Pytest-User:
        # "email" (a member) or "email|admin".
        who = req.headers.get("X-Pytest-User")
        if not who:
            return admin
        email, _, role = who.partition("|")
        return identity.User(email, role or "member", "password")
    monkeypatch.setattr(identity, "resolve", as_tested)
    yield


@pytest.fixture
def person(db):
    """Factory: a pytest person who has finished setup — returns
    (Person, session token, password). The setup used the current phone
    code, so sign in with the NEXT one: accounts.code_at(p.totp_secret,
    p.totp_last_step + 1)."""
    import time
    from processing import accounts

    def _make(email="pytest-member@example.invalid", role="member", password="pytest correct horse battery"):
        p, invite = accounts.add_person(db, email, "", role, by="pytest")
        code = accounts.code_at(p.totp_secret, int(time.time() // accounts.STEP))
        p, token = accounts.accept_invite(db, invite, password, code)
        return p, token, password
    return _make
