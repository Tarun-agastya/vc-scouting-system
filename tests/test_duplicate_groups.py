"""
Possible duplicates shown and merged as ONE entry per company (27 Oct 2026):
every copy a column, a pick per field, one merge for all of them.
"""
import asyncio

from database.models import DuplicateReview, MergeSnapshot, Startup
from processing import duplicate_groups as dg


def _three_copies(make):
    """A (site a), B (no site), C (site c) — same name, nothing else agrees,
    so the matcher stages A~B and A~C for a person instead of merging."""
    a, _ = make("Group Trio", website="pytest-group-trio-a.com", country="Austria",
                description="CRM for startups", tags=["crm"], source_url="https://pytest/ga")
    b, sb = make("Group Trio", description="an AI-native CRM platform", tags=["ai"],
                 source_url="https://pytest/gb")
    c, sc = make("Group Trio", website="pytest-group-trio-c.com", description="CRM, made in Lyon",
                 source_url="https://pytest/gc")
    assert len({a, b, c}) == 3 and sb == sc == "staged_duplicate"
    # Storage keeps one pending review per (startup, name), so C's pair is
    # staged by the nightly duplicate sweep — added here the way it does.
    from database.connection import SessionLocal
    s = SessionLocal()
    try:
        if not s.query(DuplicateReview).filter(DuplicateReview.incoming_id == c).first():
            s.add(DuplicateReview(review_type="possible_duplicate", master_id=a, incoming_id=c,
                                  master_name="PYTEST Group Trio", incoming_name="PYTEST Group Trio",
                                  risk_level="high", source="dedup_run", status="pending",
                                  evidence={"held_because": "two different domains"}))
            s.commit()
    finally:
        s.close()
    return a, b, c


def _mine(groups):
    return [g for g in groups if "Group Trio" in g["keeper_name"]]


def test_three_copies_are_one_entry_with_the_oldest_as_keeper(make, db):
    a, b, c = _three_copies(make)
    (g,) = _mine(dg.list_groups(db))
    assert g["group_id"] == a and g["record_count"] == 3 and g["review_count"] == 2
    assert [r["id"] for r in g["records"]] == [a, b, c]


def test_preview_has_a_column_per_copy_and_sensible_defaults(make, db):
    a, b, c = _three_copies(make)
    pv = dg.preview(db, b)                       # any member finds the group
    assert [r["id"] for r in pv["records"]] == [a, b, c] and pv["records"][0]["keeper"]
    f = {x["field"]: x for x in pv["fields"]}
    assert f["description"]["differs"] and f["description"]["default"] == [a]
    assert f["website"]["default"] == [a]
    assert f["tags"]["list"] and set(f["tags"]["default"]) == {a, b}, "a list takes every copy's entries"


def test_merge_takes_picks_from_any_copy_and_removes_the_copies(make, db):
    a, b, c = _three_copies(make)
    res = dg.merge_group(db, a, picks={"description": [c], "tags": [a, b]})
    assert res["merged"] == 2 and len(res["snapshots"]) == 2
    db.expire_all()
    keeper = db.query(Startup).filter(Startup.id == a).first()
    assert keeper.description == "CRM, made in Lyon"
    assert keeper.website.endswith("pytest-group-trio-a.com")
    assert set(keeper.tags) == {"crm", "ai"}
    assert db.query(Startup).filter(Startup.id.in_([b, c])).count() == 0
    assert db.query(DuplicateReview).filter(DuplicateReview.master_id == a,
                                            DuplicateReview.status == "pending").count() == 0
    assert _mine(dg.list_groups(db)) == []


def test_undoing_the_first_merge_restores_the_keepers_values(make, db):
    from processing.field_merge import undo_merge

    a, b, c = _three_copies(make)
    res = dg.merge_group(db, a, picks={"description": [c]})
    first = db.query(MergeSnapshot).filter(MergeSnapshot.id == res["snapshots"][0]).first()
    assert first.keeper_before.get("description") == "CRM for startups"
    assert undo_merge(db, first.id)["status"] == "undone"
    db.expire_all()
    assert db.query(Startup).filter(Startup.id == a).first().description == "CRM for startups"


def test_a_copy_marked_separate_stays_and_is_remembered(make, db):
    a, b, c = _three_copies(make)
    res = dg.merge_group(db, a, separate=[b])
    assert res["merged"] == 1 and res["separate"] == 1
    db.expire_all()
    assert db.query(Startup).filter(Startup.id == b).first() is not None
    assert db.query(Startup).filter(Startup.id == c).first() is None
    rev = db.query(DuplicateReview).filter(DuplicateReview.incoming_id == b).first()
    assert rev.status == "rejected"


def test_a_copy_marked_delete_is_deleted_not_merged(make, db):
    a, b, c = _three_copies(make)
    res = dg.merge_group(db, a, picks={"description": [c]}, delete=[c])
    assert res["deleted"] == 1 and res["merged"] == 1
    db.expire_all()
    assert db.query(Startup).filter(Startup.id == a).first().description == "CRM for startups", \
        "a deleted copy's value is not taken"


def test_the_keeper_cannot_be_deleted_or_separated(make, db):
    import pytest
    a, b, c = _three_copies(make)
    with pytest.raises(ValueError):
        dg.merge_group(db, a, delete=[a])
    with pytest.raises(ValueError):
        dg.merge_group(db, a, separate=["not-in-group"])


def test_bulk_endpoint_handles_every_kind_of_row(make, db, monkeypatch):
    from api.routes import reviews as routes
    monkeypatch.setattr(routes, "_reindex", lambda *a, **k: None)
    a, b, c = _three_copies(make)
    body = routes.InboxBulk(action="delete", entries=[routes.InboxEntry(kind="dupgroup", id=a)])
    res = asyncio.run(routes.bulk_inbox_entries(body, db))
    assert res["done"] == 1 and not res["failed"]
    db.expire_all()
    assert db.query(Startup).filter(Startup.id.in_([a, b, c])).count() == 1, "copies deleted, original kept"
