import os
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from api.routes import scout, matchmaking, ingestion, sources, reviews, verification, classification, theses, regional, onepager, dedup, usage
from database.connection import init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── Startup ───────────────────────────────────────────────────────────────
    logger.info("Initializing VC Scouting Intelligence System...")

    # Create PostgreSQL tables
    init_db()

    # Ensure Qdrant collections exist
    try:
        from vector_db.qdrant_store import qdrant_store
        qdrant_store.ensure_collections()
    except Exception as exc:
        logger.warning(f"Qdrant not reachable yet — will retry on first request: {exc}")

    # No scheduler here any more. Since the API/worker split (Phase 3 of the
    # team rollout, Nov 2026) the nightly schedule and every sweep run in the
    # worker process (worker/main.py, launchd com.vcscouting.worker); this
    # process only queues jobs (processing/jobs.py) and serves the dashboard,
    # so restarting it never interrupts a run.

    logger.info("System ready. API docs at http://localhost:8000/docs")
    yield

    # ── Shutdown ──────────────────────────────────────────────────────────────
    logger.info("System shutdown complete")


app = FastAPI(
    title="VC Scouting Intelligence System",
    description=(
        "AI-powered startup discovery, analysis, and investor matchmaking platform. "
        "Powered by Qwen3:14b + Qdrant + PostgreSQL."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(scout.router,       prefix="/scout",       tags=["Scouting"])
app.include_router(matchmaking.router, prefix="/matchmaking", tags=["Matchmaking"])
app.include_router(ingestion.router,   prefix="/ingestion",   tags=["Ingestion"])
app.include_router(sources.router,     prefix="/sources",     tags=["Sources"])
app.include_router(reviews.router,     prefix="/reviews",     tags=["Reviews"])
app.include_router(verification.router, prefix="/verification", tags=["Verification"])
app.include_router(classification.router, prefix="/classification", tags=["Classification"])
app.include_router(theses.router,      prefix="/theses",       tags=["Theses"])
# Phase RC — regional company register. Its own prefix and its own dashboard
# page on purpose: it is a separate dataset from `startups` (established local
# employers for membership outreach, not an investment funnel) and must not be
# buried among them. Reads/writes only `regional_companies`.
app.include_router(regional.router,    prefix="/regional",     tags=["Regional"])
# One-pager generator. Drives templates/one_pager/ as a SUBPROCESS and never
# imports it — see api/routes/onepager.py's docstring. That boundary is what
# keeps a generator crash or hang from taking this process down with it, and
# tests/test_one_pager_isolation.py enforces it.
app.include_router(onepager.router,    prefix="/onepager",     tags=["One-Pager"])
app.include_router(dedup.router,       prefix="/dedup",        tags=["Deduplication"])
app.include_router(usage.router,       prefix="/usage",        tags=["Usage"])


@app.get("/health", tags=["System"])
async def health():
    """Quick health check — startup count, and whether the worker is alive.
    "ok" describes this process; a dead worker shows under "worker" (queued
    work waits for it) rather than failing the check, so a deploy's health
    probe of a new API copy does not depend on the worker."""
    try:
        from vector_db.qdrant_store import qdrant_store
        count = qdrant_store.get_startup_count()
    except Exception:
        count = -1
    try:
        from processing import jobs
        worker = jobs.worker_state()
    except Exception as exc:
        worker = {"alive": False, "error": str(exc)}
    return {"status": "ok", "startups_in_db": count, "worker": worker}


# ── Team dashboard (static SPA) ───────────────────────────────────────────────
# Served by this same process so there is no second service, no CORS, and it is
# reachable on the office LAN the moment the API is up. Mounted AFTER the API
# routers so a static path can never shadow an endpoint.


class _RevalidatingStaticFiles(StaticFiles):
    """
    Plain StaticFiles sends Last-Modified/ETag but no Cache-Control, which
    leaves the browser free to use heuristic caching — no explicit directive
    means "use your own guess," and that guess is allowed to be "don't even
    ask the server." Found live 14 Aug 2026: a dashboard tab left open
    across several same-day JS deploys (fixes shipped and confirmed correct
    server-side, curl'd directly) kept running the OLD code, because
    navigating the SPA's hash routes (#/browse etc.) never re-fetches the
    already-loaded ES modules — only a real page load does, and heuristic
    caching meant even that wasn't guaranteed to ask. `no-cache` (despite
    the name) doesn't disable caching — it forces a revalidation request on
    every load, which is a cheap conditional GET returning 304 when nothing
    changed (confirmed: ETag stays intact), so this costs nothing when the
    dashboard hasn't changed and guarantees a fresh module the moment it has.
    """
    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


_UI_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui", "static"
)
if os.path.isdir(_UI_DIR):
    app.mount("/dashboard", _RevalidatingStaticFiles(directory=_UI_DIR, html=True), name="dashboard")
    logger.info("Team dashboard mounted at /dashboard")
else:
    logger.warning(f"Dashboard directory not found at {_UI_DIR} — /dashboard disabled")


@app.get("/", include_in_schema=False)
async def root():
    """Root previously 404'd — send people to the dashboard."""
    return RedirectResponse(url="/dashboard/")
