import os
import asyncio
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from api.routes import scout, matchmaking, ingestion, sources, reviews, verification, classification, theses, regional, onepager, dedup, usage, trash, activity, usecases, auth
from api import identity
from database.connection import init_db
from processing import actor, log_privacy

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger(__name__)
# No search words in the log files (processing/log_privacy.py). uvicorn has
# set up its own handlers by the time this module is imported.
log_privacy.install()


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

# Only HubDrive's own pages may read its answers. Until 24 Nov 2026 this was
# allow_origins=["*"] with credentials: any website open in a browser on the
# Mac could read every startup and review. The dashboard is same-origin and
# never needed CORS at all; the list is HubDrive's own addresses and the
# door's (api/identity.py).
app.add_middleware(
    CORSMiddleware,
    allow_origins=identity.allowed_origins(),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _record_change(user, method, path, status):
    from database.connection import SessionLocal
    from database.models import AuditEvent
    db = SessionLocal()
    try:
        db.add(AuditEvent(user_name=user.name, role=user.role, via=user.via,
                          method=method, path=path[:500], status=status))
        db.commit()
    except Exception as exc:
        logger.warning(f"[Audit] could not record {method} {path}: {exc}")
    finally:
        db.close()


# Open without signing in (Dec 2026): how one signs in, the dashboard's own
# code (HTML/JS/CSS — no data: every number on its pages comes from the API,
# which asks for a sign-in), and the health check (status and a count only).
PUBLIC_PATHS = {"/", "/health", "/robots.txt", "/auth/status", "/auth/signin", "/auth/invite/look",
                "/auth/invite/accept"}


def _public(path: str) -> bool:
    return path in PUBLIC_PATHS or path == "/dashboard" or path.startswith("/dashboard/")


@app.middleware("http")
async def not_for_search_engines(request: Request, call_next):
    """HubDrive must not be findable without its link (GT Hub, 8 Dec 2026, for
    hosting): every answer tells search engines not to index, follow or keep
    it — on top of /robots.txt and the pages' own robots meta tag."""
    response = await call_next(request)
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive, nosnippet"
    return response


@app.middleware("http")
async def who_and_what(request: Request, call_next):
    """Who is asking (api/identity.py), no changes from other websites, and a
    record of every change with the person's name (AuditEvent)."""
    if request.method not in _SAFE_METHODS and not identity.origin_ok(request):
        return JSONResponse({"detail": "Changes can only be made from HubDrive's own pages"},
                            status_code=403)
    user = await asyncio.to_thread(identity.resolve, request)
    if user is None:
        if _public(request.url.path):
            return await call_next(request)
        return JSONResponse({"detail": "Sign in to HubDrive first"}, status_code=401)
    request.state.user = user
    # Who and why for everything this request changes (the change log, the
    # trash): copied into the endpoint's context, thread pool included.
    actor.set_actor(user.name, identity.delete_reason(request))
    response = await call_next(request)
    if request.method not in _SAFE_METHODS:
        await asyncio.to_thread(_record_change, user, request.method, request.url.path,
                                response.status_code)
    return response


# Outermost: a request for any other host name is refused before anything
# else runs (DNS rebinding — api/identity.allowed_hosts).
app.add_middleware(TrustedHostMiddleware, allowed_hosts=identity.allowed_hosts())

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
# Who changed what, and the trash every delete goes to (24 Nov 2026).
app.include_router(trash.router,       prefix="/trash",        tags=["Trash"])
app.include_router(activity.router,    prefix="/activity",     tags=["Activity"])
app.include_router(usecases.router,    prefix="/usecases",     tags=["Ask HubDrive"])
# Signing in and the People list (processing/accounts.py, Dec 2026).
app.include_router(auth.router,        prefix="/auth",         tags=["Sign-in"])


@app.get("/whoami", tags=["System"])
def whoami(request: Request):
    """The signed-in person and what they may do — for the dashboard's header."""
    user = identity.current_user(request)
    # can_delete: remove from the trash for good (everyone may delete INTO it).
    return {"name": user.name, "role": user.role, "via": user.via, "can_delete": user.role == "admin"}


@app.get("/health", tags=["System"])
def health():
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


@app.get("/robots.txt", include_in_schema=False)
def robots_txt():
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse("User-agent: *\nDisallow: /\n")


@app.get("/", include_in_schema=False)
def root():
    """Root previously 404'd — send people to the dashboard."""
    return RedirectResponse(url="/dashboard/")
