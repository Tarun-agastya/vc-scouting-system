"""
"Not a startup — delete and never add again" (14 Oct 2026, DZ.S), and the
one-pager delete.
"""
import json

import pytest

from database.models import DuplicateReview, ExcludedEntity, Startup
from processing import exclusions


def _run(coro):
    """asyncio.run, then give later tests an event loop again (asyncio.run
    leaves none behind, which broke tests/test_gmail_imap.py)."""
    import asyncio as _asyncio
    if not _asyncio.iscoroutine(coro):
        return coro
    import asyncio
    try:
        return asyncio.run(coro)
    finally:
        asyncio.set_event_loop(asyncio.new_event_loop())


def test_a_blocked_name_is_never_ingested_again(make, db):
    """The DZ.S failure: deleting only removed it, and the next crawl inserted it again."""
    rid, _ = make("Excl Broadband", website="pytest-excl-broadband.com", country="Germany",
                  description="gigabit broadband software")
    assert rid
    done = exclusions.remove_startup(db, rid, block=True, reason="not a startup")
    assert done["blocked"] and db.query(Startup).filter(Startup.id == rid).count() == 0
    rid2, status2 = make("Excl Broadband", country="Germany", description="gigabit broadband software")
    assert (rid2, status2) == (None, None)
    # same company, different spelling / punctuation — normalised
    rid3, _ = make("Excl. Broadband GmbH", country="Germany")
    assert rid3 is None


def test_the_company_domain_blocks_a_renamed_copy(make, db):
    rid, _ = make("Excl Domainco", website="pytest-excl-domainco.com", country="Germany")
    exclusions.remove_startup(db, rid, block=True)
    rid2, _ = make("Excl Totally Different Name", website="pytest-excl-domainco.com", country="Germany")
    assert rid2 is None


def test_deleting_without_blocking_lets_it_come_back(make, db):
    rid, _ = make("Excl Plain Delete", country="Germany", description="x")
    exclusions.remove_startup(db, rid, block=False)
    assert db.query(ExcludedEntity).filter(ExcludedEntity.name.like("PYTEST Excl Plain%")).count() == 0
    rid2, status2 = make("Excl Plain Delete", country="Germany", description="x")
    assert rid2 and status2 == "new_master"


def test_allowing_again_lifts_the_block(make, db):
    rid, _ = make("Excl Allow Again", country="Germany")
    exclusions.remove_startup(db, rid, block=True)
    assert make("Excl Allow Again", country="Germany")[0] is None
    db.query(ExcludedEntity).filter(ExcludedEntity.name.like("PYTEST Excl Allow%")).delete(synchronize_session=False)
    db.commit()
    assert make("Excl Allow Again", country="Germany")[0] is not None


def test_a_copy_of_every_deleted_record_is_kept(make, db, tmp_path):
    rid, _ = make("Excl Backup Copy", country="Germany", description="widgets")
    exclusions.remove_startup(db, rid, block=False, reason="test")
    files = list((tmp_path / "deletions").glob("manual_*.jsonl"))
    assert len(files) == 1
    rec = json.loads(files[0].read_text(encoding="utf-8").splitlines()[-1])
    assert rec["startup"]["name"] == "PYTEST Excl Backup Copy" and rec["startup"]["description"] == "widgets"


def test_its_pending_reviews_go_with_it(make, db):
    a, _ = make("Excl Pending A", website="pytest-excl-pending-a.com", country="Germany", description="a")
    b, _ = make("Excl Pending B", website="pytest-excl-pending-b.com", country="Germany", description="b")
    db.add(DuplicateReview(review_type="field_update", master_id=a, master_name="PYTEST Excl Pending A",
                           incoming_data={}, evidence={}, risk_level="high", confidence=1.0,
                           source="pytest", status="pending", proposed_changes={"city": {"old": "x", "new": "y"}}))
    db.commit()
    exclusions.remove_startup(db, a, block=True)
    assert db.query(DuplicateReview).filter(DuplicateReview.master_id == a).count() == 0
    assert db.query(Startup).filter(Startup.id == b).count() == 1, "only the chosen record is removed"


def test_a_missing_record_is_reported_not_raised(db):
    assert exclusions.remove_startup(db, "00000000-0000-0000-0000-000000000000", block=True) is None


# ── one-pager delete ──────────────────────────────────────────────────────────

def test_deleting_a_one_pager_removes_only_its_own_files(tmp_path, monkeypatch):
    """It goes to the trash (24 Nov 2026): its files leave data/, the space is
    freed when the trash is emptied, and a neighbour with a similar name stays."""
    from api.routes import onepager as route
    from processing import trash

    data = tmp_path / "data"
    (data / "decks").mkdir(parents=True)
    (data / "assets" / "pytest_acme").mkdir(parents=True)
    (data / "assets" / "pytest_acme_two").mkdir(parents=True)
    for name in ("pytest_acme.de.yaml", "pytest_acme.en.yaml", "pytest_acme_two.de.yaml", "pytest_acme_two.en.yaml"):
        (data / name).write_text("name: x\n")
    (data / "assets" / "pytest_acme" / "logo.png").write_bytes(b"x" * 2000)
    (data / "assets" / "pytest_acme_two" / "logo.png").write_bytes(b"y" * 10)
    (data / "decks" / "pytest_acme.pdf").write_bytes(b"d" * 5000)
    (data / "decks" / "pytest_acme_two.pdf").write_bytes(b"d")
    monkeypatch.setattr(route, "_DATA_DIR", data)
    monkeypatch.setattr(route, "_DECKS_DIR", data / "decks")
    monkeypatch.setattr(trash, "FILES_DIR", tmp_path / "trash")

    disk = _run(route.one_pager_disk("pytest_acme"))
    assert disk["bytes"] >= 7000 and disk["has_deck"] and disk["has_images"]
    res = _run(route.delete_one_pager("pytest_acme"))
    assert res["in_trash_bytes"] >= 7000
    left = sorted(p.name for p in data.rglob("*") if p.is_file())
    assert left == ["logo.png", "pytest_acme_two.de.yaml", "pytest_acme_two.en.yaml", "pytest_acme_two.pdf"], \
        "a one-pager whose name merely starts with the same letters must survive"
    assert sum(1 for _ in (tmp_path / "trash").rglob("*.pdf")) == 1, "its files wait in the trash"


def test_deleting_an_unknown_or_hostile_slug_does_nothing(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from api.routes import onepager as route

    (tmp_path / "data").mkdir()
    (tmp_path / "keep.txt").write_text("keep")
    monkeypatch.setattr(route, "_DATA_DIR", tmp_path / "data")
    for bad in ("nope", "../keep", "..%2Fkeep"):
        with pytest.raises(HTTPException):
            _run(route.delete_one_pager(bad))
    assert (tmp_path / "keep.txt").exists()


def test_bulk_delete_removes_every_selected_startup_and_reports_the_rest(make, db):
    from api.routes import scout

    a, _ = make("Excl Bulk One", country="Germany", description="x")
    b, _ = make("Excl Bulk Two", country="Germany", description="y")
    out = _run(scout.bulk_delete_startups(
        scout.BulkDelete(ids=[a, b, a, "00000000-0000-0000-0000-000000000000"], block=True), db))
    assert sorted(d["id"] for d in out["deleted"]) == sorted([a, b])      # the repeated id counted once
    assert out["missing"] == ["00000000-0000-0000-0000-000000000000"] and out["failed"] == []
    db.expire_all()
    assert db.query(Startup).filter(Startup.id.in_([a, b])).count() == 0
    rid, _ = make("Excl Bulk One", country="Germany", description="x")     # block=True: it stays out
    assert rid is None


def test_bulk_delete_needs_a_selection_and_has_a_ceiling(db):
    from fastapi import HTTPException
    from api.routes import scout

    for ids in ([], [""], [str(i) for i in range(scout.MAX_BULK_DELETE + 1)]):
        with pytest.raises(HTTPException) as e:
            _run(scout.bulk_delete_startups(scout.BulkDelete(ids=ids), db))
        assert e.value.status_code == 422
