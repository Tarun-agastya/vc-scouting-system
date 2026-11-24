"""
Delete a record that is not a startup — and make sure it does not come back.

Why this exists (14 Oct 2026): "DZ.S" (the broadband company DZS, listed on an
incubator's network page) kept reappearing in the Review Inbox. Deleting a
record only removes it; the next crawl of the same page extracts the same name
and inserts it again. A deletion that should stick therefore also writes an
ExcludedEntity (normalised name + the company's own domain), which
upsert_startup checks before storing anything.

A deleted record goes to the trash for 30 days (processing/trash.py, 24 Nov
2026): restorable from the dashboard. Every deletion also still appends the
full record — all columns, plus the reviews that named it — to
backups/deletions/manual_<date>.jsonl.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent.parent
EXPORT_DIR = _ROOT / "backups" / "deletions"


def _row(obj) -> dict:
    return {c.name: getattr(obj, c.name) for c in obj.__table__.columns}


def is_excluded(db, name: str, website: Optional[str] = None):
    """The ExcludedEntity matching this name (or this company's own domain), else None."""
    from database.models import ExcludedEntity
    from processing.auto_merge import real_domain
    from processing.deduplicator import normalize_company_name

    n = normalize_company_name(name or "")
    if n:
        hit = db.query(ExcludedEntity).filter(ExcludedEntity.normalized_name == n).first()
        if hit:
            return hit
    d = real_domain(website)
    if d:
        return db.query(ExcludedEntity).filter(ExcludedEntity.domain == d).first()
    return None


def remove_startup(db, startup_id, *, block: bool, reason: str = "", keep_review_id=None,
                   to_trash: bool = True) -> Optional[dict]:
    """
    Remove one startup (row, its Qdrant point, the reviews and suppressions
    that name it). With block=True, also exclude its name and domain from
    future ingestion. Returns {"id", "name", "blocked", "trash_id"} or None
    if it was already gone. Commits.

    It goes to the trash (processing/trash.py) for 30 days, with who deleted
    it and why — restorable, block included. to_trash=False only for "Kept
    out" (processing/legitimacy.move_out), which has its own Restore.
    """
    from database.models import DuplicateReview, ExcludedEntity, Startup, SuppressedMatch
    from processing.auto_merge import real_domain
    from processing.deduplicator import normalize_company_name
    from vector_db.qdrant_store import qdrant_store

    row = db.query(Startup).filter(Startup.id == startup_id).first()
    if row is None:
        return None
    name, website = row.name, row.website
    reviews = db.query(DuplicateReview).filter(
        (DuplicateReview.master_id == startup_id) | (DuplicateReview.incoming_id == startup_id)).all()

    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    with open(EXPORT_DIR / f"manual_{datetime.now():%Y%m%d}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "blocked": block,
                            "reason": reason, "startup": _row(row), "reviews": [_row(r) for r in reviews]},
                           default=str, ensure_ascii=False) + "\n")

    q = db.query(DuplicateReview).filter(
        (DuplicateReview.master_id == startup_id) | (DuplicateReview.incoming_id == startup_id))
    if keep_review_id is not None:
        q = q.filter(DuplicateReview.id != keep_review_id, DuplicateReview.status == "pending")
    q.delete(synchronize_session=False)
    db.query(SuppressedMatch).filter(
        (SuppressedMatch.master_id == startup_id) | (SuppressedMatch.other_id == startup_id)
    ).delete(synchronize_session=False)
    blocked_ids = []
    if block:
        n = normalize_company_name(name or "")
        if n and not db.query(ExcludedEntity).filter(ExcludedEntity.normalized_name == n).first():
            ex = ExcludedEntity(normalized_name=n, domain=real_domain(website), name=name,
                                reason=reason or "Not a startup (deleted from the dashboard)")
            db.add(ex)
            db.flush()
            blocked_ids.append(str(ex.id))
    trash_id = None
    if to_trash:
        from processing import actor, trash
        item = trash.put(db, "startup", startup_id, name, trash.row_data(row),
                         extra={"blocked_ids": blocked_ids}, reason=actor.reason() or reason)
        db.flush()
        trash_id = str(item.id)
    db.delete(row)
    db.commit()
    try:
        qdrant_store.delete_startup(str(startup_id))
    except Exception as exc:
        logger.warning(f"[Exclusions] Qdrant delete failed for {startup_id}: {exc}")
    logger.info(f"[Exclusions] deleted '{name}' ({startup_id}); blocked={block}")
    return {"id": str(startup_id), "name": name, "blocked": block, "trash_id": trash_id}
