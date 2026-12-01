"""
The trash: every delete in HubDrive lands here for 30 days (24 Nov 2026, owner).

  put()       called by each delete path with what it is about to remove
  restore()   puts it back exactly as it was — anyone may
  purge()     removes it for good — the owner only (the API checks)
  purge_expired()  the nightly job: items older than KEEP_DAYS

Who deleted and why come from processing/actor.py (the signed-in person and
the reason the dashboard made them give). A purged item keeps its row
without the data, so "who deleted what, and why" stays answerable.

Kinds and how each comes back:
  startup           the row with all its columns, re-scored and re-indexed for
                    search; a block-list entry the delete made is lifted.
                    The reviews that named it are not restored (they were
                    about the old state).
  regional_company  the row.
  one_pager         its files, moved to backups/trash/one_pager/<id>/ on
                    delete and moved back on restore.
  web_source, rss_feed, theme
                    the config entry, re-added through the normal add path.
  use_case          an Ask HubDrive request with its results and timeline.
"""
import json
import logging
import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from processing import actor

logger = logging.getLogger(__name__)

KEEP_DAYS = 30
ROOT = Path(__file__).resolve().parent.parent
FILES_DIR = ROOT / "backups" / "trash"

KIND_LABEL = {"startup": "Startup", "regional_company": "Regional company", "one_pager": "One-pager",
              "web_source": "Web source", "rss_feed": "RSS feed", "theme": "Theme",
              "use_case": "Ask HubDrive request"}


def _jsonable(value):
    return json.loads(json.dumps(value, default=str, ensure_ascii=False))


def row_data(obj) -> dict:
    return _jsonable({c.name: getattr(obj, c.name) for c in obj.__table__.columns})


def _revive(model, data: dict):
    """A model instance from row_data() — dates and ids back to their types."""
    from sqlalchemy import DateTime
    from sqlalchemy.dialects.postgresql import UUID

    kwargs = {}
    for col in model.__table__.columns:
        if col.name not in data:
            continue
        v = data[col.name]
        if v is not None and isinstance(col.type, DateTime):
            v = datetime.fromisoformat(v)
        elif v is not None and isinstance(col.type, UUID):
            v = uuid.UUID(str(v))
        kwargs[col.name] = v
    return model(**kwargs)


def put(db, kind: str, item_id, name: str, data: dict, extra: Optional[dict] = None,
        reason: Optional[str] = None):
    """Add one deleted thing. Does not commit — it goes with the delete itself."""
    from database.models import TrashItem

    now = datetime.utcnow()
    item = TrashItem(kind=kind, item_id=str(item_id), name=(name or "")[:500], data=_jsonable(data),
                     extra=_jsonable(extra or {}), status="trashed", deleted_by=actor.who_or_automatic(),
                     reason=(reason or actor.reason() or "")[:2000], deleted_at=now,
                     expires_at=now + timedelta(days=KEEP_DAYS))
    db.add(item)
    return item


def move_files_in(trash_id, files: list, base: Path) -> list:
    """Move a one-pager's files into the trash folder, keeping their paths
    relative to `base`. Returns those relative paths."""
    dest = FILES_DIR / "one_pager" / str(trash_id)
    moved = []
    for src in files:
        rel = Path(src).resolve().relative_to(base.resolve())
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(target))
        moved.append(str(rel))
    return moved


def list_items(db, status: str = "trashed", limit: int = 200) -> list:
    from database.models import TrashItem

    q = db.query(TrashItem)
    if status != "all":
        q = q.filter(TrashItem.status == status)
    rows = q.order_by(TrashItem.deleted_at.desc()).limit(max(1, min(limit, 1000))).all()
    return [to_dict(r) for r in rows]


def to_dict(r) -> dict:
    data = r.data or {}
    return {
        "id": str(r.id), "kind": r.kind, "kind_label": KIND_LABEL.get(r.kind, r.kind),
        "item_id": r.item_id, "name": r.name, "status": r.status, "reason": r.reason,
        "deleted_by": r.deleted_by, "deleted_at": r.deleted_at.isoformat() if r.deleted_at else None,
        "expires_at": r.expires_at.isoformat() if r.expires_at else None,
        "restored_by": r.restored_by, "restored_at": r.restored_at.isoformat() if r.restored_at else None,
        "purged_by": r.purged_by, "purged_at": r.purged_at.isoformat() if r.purged_at else None,
        "summary": _summary(r.kind, data),
    }


def _summary(kind: str, data: dict) -> str:
    if kind == "startup":
        place = ", ".join(x for x in (data.get("city"), data.get("country")) if x)
        return " · ".join(x for x in (data.get("short_description") or "", place, data.get("website") or "") if x)[:300]
    if kind == "regional_company":
        return " · ".join(str(x) for x in (data.get("city"), data.get("branche")) if x)[:300]
    if kind in ("web_source", "rss_feed"):
        return data.get("url") or data.get("primary_url") or ""
    if kind == "one_pager":
        return f"{len((data or {}).get('files') or [])} files"
    if kind == "use_case":
        areas = ((data or {}).get("breakdown") or {}).get("areas") or []
        return " · ".join(a.get("title", "") for a in areas)[:300]
    return ""


# ── Restore ──────────────────────────────────────────────────────────────────

class RestoreError(Exception):
    pass


def restore(db, trash_id) -> dict:
    """Put one item back. Raises LookupError if it's not in the trash,
    RestoreError if it can't go back (e.g. it exists again). Commits."""
    from database.models import TrashItem

    item = db.query(TrashItem).filter(TrashItem.id == trash_id).first()
    if item is None or item.status != "trashed":
        raise LookupError("not in the trash")
    getattr(_Restore, item.kind)(db, item)
    item.status, item.restored_by, item.restored_at = "restored", actor.who_or_automatic(), datetime.utcnow()
    db.commit()
    logger.info(f"[Trash] restored {item.kind} '{item.name}' by {item.restored_by}")
    return to_dict(item)


class _Restore:
    @staticmethod
    def startup(db, item):
        from database.models import ExcludedEntity, Startup
        from processing.change_log import changes_from

        if db.query(Startup).filter(Startup.id == item.item_id).first() is not None:
            raise RestoreError(f"'{item.name}' is already back in HubDrive (found again by a crawl)")
        with changes_from("restore", detail=f"from the trash ({item.id})"):
            row = _revive(Startup, item.data)
            db.add(row)
            for ex_id in (item.extra or {}).get("blocked_ids") or []:
                db.query(ExcludedEntity).filter(ExcludedEntity.id == ex_id).delete(synchronize_session=False)
            db.flush()
        try:
            from api.routes.reviews import _reindex
            _reindex(db, row)
        except Exception as exc:     # back in the table; search catches up on the next re-index
            logger.warning(f"[Trash] re-index after restoring '{item.name}' failed: {exc}")

    @staticmethod
    def regional_company(db, item):
        from database.models import RegionalCompany

        if db.query(RegionalCompany).filter(RegionalCompany.id == item.item_id).first() is not None:
            raise RestoreError(f"'{item.name}' is already back in the register")
        db.add(_revive(RegionalCompany, item.data))

    @staticmethod
    def one_pager(db, item):
        base = Path(item.extra["base"])
        src = FILES_DIR / "one_pager" / str(item.id)
        clashes = [rel for rel in item.data["files"] if (base / rel).exists()]
        if clashes:
            raise RestoreError(f"a one-pager '{item.name}' exists again — delete or rename it first")
        for rel in item.data["files"]:
            target = base / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src / rel), str(target))
        shutil.rmtree(src, ignore_errors=True)

    @staticmethod
    def use_case(db, item):
        from database.models import CandidateEvent, UseCase, UseCaseCandidate

        if db.query(UseCase).filter(UseCase.id == item.item_id).first() is not None:
            raise RestoreError(f"'{item.name}' is already back")
        from processing.use_case_board import _set_tag, tag_for

        uc = _revive(UseCase, item.data)
        db.add(uc)
        for c in (item.extra or {}).get("candidates") or []:
            cand = _revive(UseCaseCandidate, c)
            db.add(cand)
            # Its tag came off the startups when it was deleted; put it back.
            if cand.startup_id and (cand.stage or "found") != "found":
                _set_tag(db, cand.startup_id, tag_for(uc), True)
        for e in (item.extra or {}).get("events") or []:
            db.add(_revive(CandidateEvent, e))

    @staticmethod
    def web_source(db, item):
        from config.source_loader import add_web_source
        try:
            add_web_source(item.data)
        except ValueError as exc:
            raise RestoreError(str(exc))

    @staticmethod
    def rss_feed(db, item):
        from config.source_loader import add_rss_feed
        try:
            add_rss_feed(item.data)
        except ValueError as exc:
            raise RestoreError(str(exc))

    @staticmethod
    def theme(db, item):
        from config.thesis_loader import add_thesis
        try:
            add_thesis(item.data)
        except ValueError as exc:
            raise RestoreError(str(exc))


# ── For good ─────────────────────────────────────────────────────────────────

def purge(db, trash_id) -> dict:
    """Remove one item for good. Commits."""
    from database.models import TrashItem

    item = db.query(TrashItem).filter(TrashItem.id == trash_id).first()
    if item is None or item.status != "trashed":
        raise LookupError("not in the trash")
    _purge(item, actor.who_or_automatic())
    db.commit()
    return to_dict(item)


def _purge(item, by: str) -> None:
    if item.kind == "one_pager":
        shutil.rmtree(FILES_DIR / "one_pager" / str(item.id), ignore_errors=True)
    if item.kind == "use_case":
        item.extra = None            # its results — the pasted text is in data
    item.status, item.data, item.purged_by, item.purged_at = "purged", None, by, datetime.utcnow()


def purge_all(db) -> int:
    from database.models import TrashItem

    items = db.query(TrashItem).filter(TrashItem.status == "trashed").all()
    for item in items:
        _purge(item, actor.who_or_automatic())
    db.commit()
    return len(items)


def purge_expired(db, now: Optional[datetime] = None) -> int:
    """Nightly: everything past its 30 days."""
    from database.models import TrashItem

    now = now or datetime.utcnow()
    items = db.query(TrashItem).filter(TrashItem.status == "trashed", TrashItem.expires_at < now).all()
    for item in items:
        _purge(item, f"{actor.AUTOMATIC} — after {KEEP_DAYS} days")
    db.commit()
    return len(items)
