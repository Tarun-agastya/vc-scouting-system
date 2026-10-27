"""Paid-service credits left, for the dashboard — see processing/search_credits.py."""
import asyncio

from fastapi import APIRouter

router = APIRouter()


@router.get("/credits")
async def credits(refresh: bool = False):
    from processing import search_credits
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, lambda: search_credits.status(force=refresh))
