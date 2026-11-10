"""
Creates `jobs`, `pipeline_runs` and `worker_heartbeat` — the queue between the
API and the worker, the run history the dashboard reads, and the worker's sign
of life (Phase 3 of the team rollout, Nov 2026).

See database/models.py::Job, PipelineRun and WorkerHeartbeat for why each
exists. The API and the worker also create them on start-up (init_db); this
script is for doing it ahead of a deploy. Safe to run repeatedly.

Usage:
    python3 scripts/migrate_jobs.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database.connection import engine
from database.models import Base, Job, PipelineRun, WorkerHeartbeat


def run():
    Base.metadata.create_all(bind=engine, tables=[Job.__table__, PipelineRun.__table__,
                                                  WorkerHeartbeat.__table__])
    print("  ✓  created jobs, pipeline_runs, worker_heartbeat (or they already existed)")


if __name__ == "__main__":
    run()
