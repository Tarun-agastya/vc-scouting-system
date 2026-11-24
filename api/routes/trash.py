"""
The trash (processing/trash.py): what was deleted, by whom and why.

  GET    /trash                 items in the trash (status=trashed|restored|purged|all)
  POST   /trash/{id}/restore    put one back — anyone
  DELETE /trash/{id}            remove one for good — the owner only
  POST   /trash/empty           remove everything for good — the owner only
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from api.identity import require_owner
from database.connection import get_db
from processing import trash

router = APIRouter()


@router.get("")
def list_trash(status: str = "trashed", limit: int = 200, db: Session = Depends(get_db)):
    if status not in ("trashed", "restored", "purged", "all"):
        raise HTTPException(status_code=422, detail="status must be trashed, restored, purged or all")
    return {"items": trash.list_items(db, status=status, limit=limit), "keep_days": trash.KEEP_DAYS}


@router.post("/{trash_id}/restore")
def restore_item(trash_id: str, db: Session = Depends(get_db)):
    try:
        return {"status": "restored", "item": trash.restore(db, trash_id)}
    except LookupError:
        raise HTTPException(status_code=404, detail="Not in the trash any more")
    except trash.RestoreError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc))


@router.delete("/{trash_id}", dependencies=[Depends(require_owner)])
def purge_item(trash_id: str, db: Session = Depends(get_db)):
    try:
        return {"status": "purged", "item": trash.purge(db, trash_id)}
    except LookupError:
        raise HTTPException(status_code=404, detail="Not in the trash any more")


@router.post("/empty", dependencies=[Depends(require_owner)])
def empty_trash(db: Session = Depends(get_db)):
    return {"status": "emptied", "purged": trash.purge_all(db)}
