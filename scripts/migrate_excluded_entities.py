"""
Creates `excluded_entities` — the "not a startup, never ingest again" block
list (processing/exclusions.py; DZ.S, 14 Oct 2026). Starts empty. Safe to run
repeatedly (create_all's checkfirst); the API also creates it at startup.

Usage:
    python3 scripts/migrate_excluded_entities.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database.connection import engine
from database.models import Base, ExcludedEntity


def run():
    Base.metadata.create_all(bind=engine, tables=[ExcludedEntity.__table__])
    print("  ✓  created excluded_entities (or already existed)")


if __name__ == "__main__":
    run()
