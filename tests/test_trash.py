"""
The trash and who-changed-what (24 Nov 2026, owner):

  - a delete goes to the trash with who and why; restore puts it back exactly
  - only an admin removes things for good; the nightly job after 30 days
  - every field change records the person (HubDrive's own: nobody)
  - the Activity feed lists edits and deletes and flags what others did
"""
from datetime import datetime, timedelta

import pytest

from processing import actor, trash

MEMBER = "pytest-member@example.invalid"


@pytest.fixture(autouse=True)
def _schema():
    from database.connection import init_db
    init_db()       # trash_items, activity_seen, field_changes.changed_by — as at API start


@pytest.fixture
def files(tmp_path, monkeypatch):
    monkeypatch.setattr(trash, "FILES_DIR", tmp_path / "trash")
    return tmp_path


def _trash_row(db, item_id):
    from database.models import TrashItem
    db.expire_all()
    return db.query(TrashItem).filter(TrashItem.item_id == str(item_id)).order_by(TrashItem.deleted_at.desc()).first()


def test_a_deleted_startup_goes_to_the_trash_and_comes_back(make, db):
    from database.models import ExcludedEntity, Startup
    from processing.exclusions import remove_startup

    rid, _ = make("Trash Probe", city="Hannover", country="Germany", website="https://trashprobe.de",
                  description="Baut Software für Logistik.")
    with actor.acting_as(MEMBER, "test: a duplicate"):
        done = remove_startup(db, rid, block=True, reason="system text")
    assert done["trash_id"]
    assert db.query(Startup).filter(Startup.id == rid).count() == 0
    item = _trash_row(db, rid)
    assert (item.status, item.deleted_by, item.reason) == ("trashed", MEMBER, "test: a duplicate")
    assert item.expires_at - item.deleted_at == timedelta(days=30)
    assert db.query(ExcludedEntity).filter(ExcludedEntity.name == "PYTEST Trash Probe").count() == 1

    with actor.acting_as("pytest-other@example.invalid"):
        out = trash.restore(db, item.id)
    assert out["restored_by"] == "pytest-other@example.invalid"
    db.expire_all()
    back = db.query(Startup).filter(Startup.id == rid).one()
    assert (back.city, back.website, back.description) == ("Hannover", "https://trashprobe.de",
                                                          "Baut Software für Logistik.")
    assert db.query(ExcludedEntity).filter(ExcludedEntity.name == "PYTEST Trash Probe").count() == 0, \
        "the block the delete made is lifted"
    with pytest.raises(LookupError):
        trash.restore(db, item.id)


def test_restore_is_refused_when_it_exists_again(make, db):
    from processing.exclusions import remove_startup

    rid, _ = make("Trash Twice", city="Ulm")
    with actor.acting_as(MEMBER, "test"):
        remove_startup(db, rid, block=False)
    item = _trash_row(db, rid)
    make("Trash Twice", city="Ulm")              # found again by a crawl, same id
    with pytest.raises(trash.RestoreError):
        trash.restore(db, item.id)


def test_kept_out_does_not_also_go_to_the_trash(make, db):
    from processing.legitimacy import move_out

    rid, _ = make("Trash Keptout", city="Ulm")
    move_out(db, str(rid))
    assert _trash_row(db, rid) is None


def test_purge_keeps_who_but_not_the_data_and_expired_items_go(make, db):
    from processing.exclusions import remove_startup

    a, _ = make("Trash Purge A", city="Ulm")
    b, _ = make("Trash Purge B", city="Ulm")
    with actor.acting_as(MEMBER, "test"):
        remove_startup(db, a, block=False)
        remove_startup(db, b, block=False)
    ia, ib = _trash_row(db, a), _trash_row(db, b)
    with actor.acting_as("owner"):
        trash.purge(db, ia.id)
    ia = _trash_row(db, a)
    assert (ia.status, ia.data, ia.deleted_by, ia.purged_by) == ("purged", None, MEMBER, "owner")
    # Only this test's item is made old: purge_expired works on the live
    # database, and must never empty anyone's real trash from a test.
    ib = _trash_row(db, b)
    ib.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    assert trash.purge_expired(db) >= 1
    assert _trash_row(db, b).status == "purged"


def test_a_regional_company_and_a_one_pager_come_back(db, files, monkeypatch):
    from database.models import RegionalCompany
    from api.routes import onepager, regional

    c = RegionalCompany(name="PYTEST Trash GmbH", city="Memmingen")
    db.add(c); db.commit()
    with actor.acting_as(MEMBER, "test"):
        regional.bulk_delete_regional(regional.RegionalBulkDelete(ids=[str(c.id)]), db=db)
    item = _trash_row(db, c.id)
    trash.restore(db, item.id)
    db.expire_all()
    assert db.query(RegionalCompany).filter(RegionalCompany.name == "PYTEST Trash GmbH").count() == 1
    db.query(RegionalCompany).filter(RegionalCompany.name == "PYTEST Trash GmbH").delete()
    db.commit()

    data = files / "data"
    (data / "assets" / "pytest_op").mkdir(parents=True)
    (data / "pytest_op.de.yaml").write_text("name: x\n")
    (data / "pytest_op.en.yaml").write_text("name: x\n")
    (data / "assets" / "pytest_op" / "logo.png").write_bytes(b"png")
    monkeypatch.setattr(onepager, "_DATA_DIR", data)
    monkeypatch.setattr(onepager, "_DECKS_DIR", data / "decks")
    monkeypatch.setattr(onepager, "_safe_yaml", lambda slug, lang: data / f"{slug}.{lang}.yaml")
    with actor.acting_as(MEMBER, "test"):
        out = onepager.delete_one_pager("pytest_op")
    assert not (data / "pytest_op.de.yaml").exists() and not (data / "assets" / "pytest_op").exists()
    item = _trash_row(db, "pytest_op")
    assert sorted(item.data["files"]) == ["assets/pytest_op/logo.png", "pytest_op.de.yaml", "pytest_op.en.yaml"]
    trash.restore(db, out["trash_id"])
    assert (data / "assets" / "pytest_op" / "logo.png").read_bytes() == b"png"
    assert (data / "pytest_op.en.yaml").exists()


def test_field_changes_record_the_person(make, db):
    from database.models import FieldChange, Startup

    rid, _ = make("Trash Editor", city="Ulm")
    s = db.query(Startup).filter(Startup.id == rid).one()
    with actor.acting_as(MEMBER):
        s.city = "Augsburg"
        db.commit()
    s.city = "Kempten"
    db.commit()
    rows = (db.query(FieldChange).filter(FieldChange.startup_id == rid, FieldChange.field == "city")
            .order_by(FieldChange.changed_at).all())
    assert [(r.new_value, r.changed_by) for r in rows] == [("Augsburg", MEMBER), ("Kempten", None)]


# ── Through the API ──────────────────────────────────────────────────────────

@pytest.fixture
def client():
    from fastapi.testclient import TestClient
    from api.main import app
    return TestClient(app, base_url="http://127.0.0.1:8000")


def _door(email=MEMBER, **extra):
    """A colleague (a member) — tests/conftest.py's stand-in for a sign-in."""
    return {"X-Pytest-User": email, **extra}


def test_a_colleague_deletes_with_a_reason_restores_but_cannot_purge(client, make, db):
    rid, _ = make("Trash Api", city="Ulm")
    url = f"/scout/startup/{rid}?confirm=true"
    assert client.delete(url, headers=_door()).status_code == 422, "no reason, no delete"
    r = client.delete(url, headers=_door(**{"X-Delete-Reason": "Kein%20Startup%20%E2%80%93%20Verein"}))
    assert r.status_code == 200, r.text
    item = _trash_row(db, rid)
    assert (item.deleted_by, item.reason) == (MEMBER, "Kein Startup – Verein")

    listed = client.get("/trash", headers=_door()).json()["items"]
    assert any(i["id"] == str(item.id) for i in listed)
    assert client.delete(f"/trash/{item.id}", headers=_door()).status_code == 403
    assert client.post("/trash/empty", headers=_door()).status_code == 403
    assert client.post(f"/trash/{item.id}/restore", headers=_door()).status_code == 200


def test_activity_shows_who_did_what_and_flags_what_others_did(client, make, db):
    from database.models import Startup

    rid, _ = make("Trash Activity", city="Ulm")
    s = db.query(Startup).filter(Startup.id == rid).one()
    with actor.acting_as(MEMBER):
        s.city = "Lindau"
        db.commit()
    feed = client.get("/activity").json()          # the test admin
    mine = [e for e in feed["events"] if e.get("target") == "PYTEST Trash Activity"]
    assert mine and mine[0]["who"] == MEMBER and mine[0]["field"] == "city" and mine[0]["new"] is True
    assert client.get("/activity/unseen").json()["new"] >= 1
    client.post("/activity/seen")
    after = [e for e in client.get("/activity").json()["events"] if e.get("target") == "PYTEST Trash Activity"]
    assert after[0]["new"] is False
    theirs = client.get("/activity", headers=_door()).json()["events"]
    assert all(not e["new"] for e in theirs if e["who"] == MEMBER), "your own changes are never new to you"
