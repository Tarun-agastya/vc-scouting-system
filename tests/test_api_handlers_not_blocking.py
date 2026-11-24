"""
No API handler may be `async def` unless it awaits something.

FastAPI runs a plain `def` handler in its thread pool, side by side with
others; an `async def` handler runs on the single event loop, so its blocking
work (a SQLAlchemy query, reading YAML files, a Qdrant call) holds up every
other request meanwhile. Until 11 Nov 2026, 83 handlers were `async def` with
no `await` at all: the Review Inbox's eight requests ran one after another
(0.49 s instead of ~0.08 s), and listing one-pagers froze the whole dashboard
for 0.4 s. An AST scan, so it runs with the API, Postgres and Qdrant down.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
METHODS = {"get", "post", "put", "patch", "delete"}

# Async on purpose, with the reason.
ALLOWED = {
    # processing/trust.not_a_judgement wraps them in an async wrapper that sets
    # a contextvar around the call; rare bulk actions, not on any poll path.
    ("reviews.py", "bulk_approve_reviews"), ("reviews.py", "bulk_reject_reviews"),
    ("reviews.py", "bulk_resolve_filtered"), ("reviews.py", "bulk_resolve_grouped"),
    # streams its body through an async generator.
    ("regional.py", "export_csv"),
}


def _handlers():
    files = sorted((ROOT / "api" / "routes").glob("*.py")) + [ROOT / "api" / "main.py"]
    for f in files:
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and any(
                    isinstance(d, ast.Call) and getattr(d.func, "attr", "") in METHODS
                    for d in node.decorator_list):
                yield f.name, node


def test_async_handlers_await_something():
    blocking = [f"{fname}:{node.name}" for fname, node in _handlers()
                if (fname, node.name) not in ALLOWED
                and not any(isinstance(n, (ast.Await, ast.AsyncFor, ast.AsyncWith)) for n in ast.walk(node))]
    assert not blocking, ("these handlers are `async def` but never await — make them plain `def` "
                          f"so they run in FastAPI's thread pool: {blocking}")


def test_overview_stats_count_every_record(make, db):
    from sqlalchemy import func
    from api.routes.scout import overview_stats
    from database.models import Startup

    make("Overview Stats Probe", industry="Climate & Environment", country="Germany")
    out = overview_stats(db=db)
    assert out["total"] == db.query(func.count(Startup.id)).scalar()
    assert sum(out["tiers"].values()) == out["total"], "tiers cover every record, not the newest 1,000"
    assert out["new_7d"] >= 1 and sum(out["by_day"].values()) >= 1
    for key in ("top_industries", "top_countries"):
        counts = [n for _, n in out[key]]
        assert len(counts) <= 6 and counts == sorted(counts, reverse=True)
    assert len(out["newest"]) <= 6 and all("name" in r for r in out["newest"])
