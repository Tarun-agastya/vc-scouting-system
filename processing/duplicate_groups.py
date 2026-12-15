"""
Possible duplicates collapsed to ONE entry per company, merged in one step.

WHY (27 Oct 2026). The Review Inbox showed one row per duplicate PAIR, so a
company seen four times was four rows — Sixt, Proxima Fusion, and before the
cdtm.de fix Personio 22 times. The owner asked for one row per company with
every copy side by side, a column each, and a pick per field.

A group is a connected cluster of pending possible_duplicate reviews (A~B and
B~C put A, B and C in one group). The OLDEST record is the keeper — the
original sighting, the same convention as auto_merge — and its id is the
group's id. Nothing here is new merge machinery: each copy is merged into the
keeper through field_merge.merge_records, so each gets its own snapshot and
its own Undo in Recent merges. Values picked from other copies are applied on
the first merge (`values=`), so undoing that one rolls the keeper back.
"""
import logging
from datetime import datetime
from typing import Iterable, Optional

logger = logging.getLogger(__name__)

TYPES = ("possible_duplicate",)


def _empty(v) -> bool:
    return v in (None, "", [], {})


def _pending(db):
    from database.models import DuplicateReview

    return (db.query(DuplicateReview)
            .filter(DuplicateReview.status == "pending",
                    DuplicateReview.review_type.in_(TYPES),
                    DuplicateReview.master_id.isnot(None),
                    DuplicateReview.incoming_id.isnot(None))
            .order_by(DuplicateReview.created_at.desc()))


def clusters(reviews) -> list:
    """[(set of record ids, [reviews])] — connected components of the pairs."""
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for r in reviews:
        a, b = find(str(r.master_id)), find(str(r.incoming_id))
        if a != b:
            parent[b] = a
    groups = {}
    for r in reviews:
        root = find(str(r.master_id))
        ids, revs = groups.setdefault(root, (set(), []))
        ids.update({str(r.master_id), str(r.incoming_id)})
        revs.append(r)
    return list(groups.values())


def load_group(db, record_id: str):
    """(records oldest first, reviews) for the group containing record_id, or (None, None)."""
    from database.models import Startup

    for ids, revs in clusters(_pending(db).all()):
        if str(record_id) in ids:
            records = (db.query(Startup).filter(Startup.id.in_(list(ids)))
                       .order_by(Startup.created_at.asc()).all())
            return records, revs
    return None, None


def list_groups(db, *, q: Optional[str] = None, risk_level: Optional[str] = None,
                evidence_level: Optional[str] = None, run_id: Optional[str] = None) -> list:
    """One dict per group, newest activity first, for the inbox list."""
    from database.models import Startup

    revs = _pending(db).all()
    groups = clusters(revs)
    all_ids = set().union(*(ids for ids, _ in groups)) if groups else set()
    rows = {str(s.id): s for s in db.query(Startup).filter(Startup.id.in_(list(all_ids))).all()} if all_ids else {}

    out = []
    for ids, members in groups:
        records = sorted((rows[i] for i in ids if i in rows), key=lambda s: s.created_at or datetime.min)
        if len(records) < 2:
            continue                    # a side is already gone; the single row still shows it
        names = {s.name for s in records}
        if q and not any(q.lower() in (n or "").lower() for n in names):
            continue
        risk = "high" if any(r.risk_level == "high" for r in members) else members[0].risk_level
        if risk_level and risk != risk_level:
            continue
        if run_id and not any(r.run_id == run_id for r in members):
            continue                    # the inbox is filtered to one batch (15 Dec 2026 bug)
        levels = {(r.evidence or {}).get("evidence_level") for r in members}
        if evidence_level and evidence_level not in levels:
            continue
        keeper = records[0]
        created = [r.created_at for r in members if r.created_at]
        out.append({
            "group_id": str(keeper.id),
            "keeper_name": keeper.name,
            "names": sorted(names),
            "record_count": len(records),
            "records": [{"id": str(s.id), "name": s.name, "website": s.website,
                         "city": s.city, "created_at": s.created_at} for s in records],
            "review_ids": [str(r.id) for r in members],
            "review_count": len(members),
            "risk_level": risk,
            "last_seen": max(created) if created else None,
            "reasons": sorted({(r.evidence or {}).get("held_because") for r in members} - {None}),
        })
    out.sort(key=lambda g: g["last_seen"] or datetime.min, reverse=True)
    return out


def preview(db, group_id: str) -> Optional[dict]:
    """Every copy as a column; per field each copy's value and the default pick."""
    from processing.field_merge import MERGEABLE_FIELDS

    records, revs = load_group(db, group_id)
    if not records:
        return None
    fields = []
    for field in MERGEABLE_FIELDS:
        vals = [getattr(s, field, None) for s in records]
        if all(_empty(v) for v in vals):
            continue
        is_list = any(isinstance(v, (list, tuple)) for v in vals)
        norm = {str(sorted(v) if isinstance(v, (list, tuple)) else v).strip().casefold()
                for v in vals if not _empty(v)}
        if is_list:
            # A list is not an either/or: every copy's entries by default.
            default = [str(s.id) for s, v in zip(records, vals) if not _empty(v)]
        else:
            # The keeper's value, else the oldest copy that has one.
            default = [next(str(s.id) for s, v in zip(records, vals) if not _empty(v))]
        fields.append({"field": field, "list": is_list, "differs": len(norm) > 1,
                       "values": {str(s.id): v for s, v in zip(records, vals)},
                       "default": default})
    reasons = {}
    for r in revs:
        why = (r.evidence or {}).get("held_because") or r.llm_explanation
        if why:
            reasons.setdefault(str(r.incoming_id), why)
    return {
        "group_id": str(records[0].id),
        "records": [{"id": str(s.id), "name": s.name, "website": s.website, "city": s.city,
                     "source_url": s.source_url, "keeper": i == 0,
                     "created_at": s.created_at.isoformat() if s.created_at else None,
                     "why_flagged": reasons.get(str(s.id))}
                    for i, s in enumerate(records)],
        "review_ids": [str(r.id) for r in revs],
        "fields": fields,
    }


def _final_values(pv: dict, records, picks: Optional[dict]) -> dict:
    """{field: value} the keeper should end with, from picks (or the defaults)."""
    from processing.field_policy import merge_list_field

    by_id = {str(s.id): s for s in records}
    out = {}
    for f in pv["fields"]:
        chosen = [i for i in ((picks or {}).get(f["field"]) or f["default"]) if i in by_id]
        if not chosen:
            continue
        if f["list"]:
            merged = []
            for i in chosen:
                merged = merge_list_field(merged, f["values"][i]) or merged
            out[f["field"]] = merged
        else:
            out[f["field"]] = f["values"][chosen[0]]
    return out


def merge_group(db, group_id: str, *, picks: Optional[dict] = None,
                separate: Iterable[str] = (), delete: Iterable[str] = (),
                via: str = "human") -> Optional[dict]:
    """
    Merge every copy in the group into the keeper.

      picks     {field: [record_id, ...]} — one id for a plain field, any number
                for a list (their entries are unioned). Absent = the default.
      separate  copies that are NOT this company: their reviews are rejected
                (remembered as different), the records stay.
      delete    copies that are junk: deleted, not merged (backup kept).

    Returns counts, or None if the group no longer exists. Raises ValueError
    for an id that is not in the group or for the keeper in separate/delete.
    """
    from sqlalchemy.orm.attributes import flag_modified

    from database.models import Startup
    from processing import exclusions
    from processing.auto_merge import _repoint_or_close_other_reviews
    from processing.field_merge import merge_records
    from processing.review_actions import record_rejection
    from processing.storage import refresh_identity_fingerprint

    pv = preview(db, group_id)
    if pv is None:
        return None
    records, revs = load_group(db, group_id)
    keeper = records[0]
    ids = {str(s.id) for s in records}
    separate, delete = set(map(str, separate)), set(map(str, delete))
    bad = (separate | delete) - (ids - {str(keeper.id)})
    if bad:
        raise ValueError(f"not a copy in this group: {', '.join(sorted(bad))}")
    if separate & delete:
        raise ValueError("a copy cannot be both kept separate and deleted")

    kept = [s for s in records if str(s.id) not in separate | delete]
    values = _final_values(pv, kept, picks)
    stats = {"merged": 0, "separate": 0, "deleted": 0, "snapshots": []}

    for r in revs:
        if r.status == "pending" and {str(r.master_id), str(r.incoming_id)} & separate:
            record_rejection(db, r, commit=False)
    stats["separate"] = len(separate)
    db.commit()

    for rid in delete:
        if exclusions.remove_startup(db, rid, block=False,
                                     reason="Duplicate copy — deleted from the Review Inbox"):
            stats["deleted"] += 1
    if delete:                      # remove_startup also removed the reviews naming them
        revs = load_group(db, keeper.id)[1] or []

    keeper_id = keeper.id
    for n, loser in enumerate(s for s in kept if s.id != keeper_id):
        keeper = db.query(Startup).filter(Startup.id == keeper_id).first()
        loser = db.query(Startup).filter(Startup.id == loser.id).first()
        if keeper is None or loser is None:
            continue
        link = next((r for r in revs if r.status == "pending"
                     and {str(r.master_id), str(r.incoming_id)} == {str(keeper_id), str(loser.id)}), None)
        loser_id = loser.id
        res = merge_records(db, keeper, loser, {}, review_id=link.id if link else None,
                            values=values if n == 0 else None)
        stats["snapshots"].append(res["snapshot_id"])
        if link is not None:
            link.status, link.resolved_at = "approved", datetime.utcnow()
            ev = dict(link.evidence or {})
            ev["group_merge"] = {"via": via, "snapshot_id": res["snapshot_id"],
                                 "at": datetime.utcnow().isoformat(timespec="seconds")}
            link.evidence = ev
            flag_modified(link, "evidence")
        _repoint_or_close_other_reviews(db, loser_id, keeper_id, link.id if link else None)
        db.commit()
        stats["merged"] += 1

    keeper = db.query(Startup).filter(Startup.id == keeper_id).first()
    if keeper is not None and stats["merged"] and refresh_identity_fingerprint(keeper, flag_modified):
        db.commit()
    stats["keeper_id"] = str(keeper_id)
    logger.info(f"[DuplicateGroups] {pv['records'][0]['name']}: merged {stats['merged']}, "
                f"separate {stats['separate']}, deleted {stats['deleted']}")
    return stats
