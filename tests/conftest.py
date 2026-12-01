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
