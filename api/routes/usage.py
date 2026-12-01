"""Paid-service credits left, for the dashboard — see processing/search_credits.py."""
import asyncio

from fastapi import APIRouter

router = APIRouter()


@router.get("/credits")
async def credits(refresh: bool = False):
    from processing import search_credits
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, lambda: search_credits.status(force=refresh))


@router.get("/cloud-llm")
def cloud_llm():
    """What the cloud model may do, and how often it was used this month —
    never what was sent (reasoning/cloud_llm.py)."""
    from database.connection import SessionLocal
    from reasoning import cloud_llm as cl

    db = SessionLocal()
    try:
        return cl.status(db)
    finally:
        db.close()
