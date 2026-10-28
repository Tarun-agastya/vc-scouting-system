"""
Creates `rejected_candidates` — names the "is it a startup?" check kept out of
the startups table (processing/legitimacy.py, 27 Oct 2026). Starts empty. Safe
to run repeatedly (create_all's checkfirst).

Usage:
    python3 scripts/migrate_rejected_candidates.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database.connection import engine
from database.models import Base, RejectedCandidate


def run():
    Base.metadata.create_all(bind=engine, tables=[RejectedCandidate.__table__])
    print("  ✓  created rejected_candidates (or already existed)")


if __name__ == "__main__":
    run()
