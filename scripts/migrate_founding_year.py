"""
Adds the founding year's proof to startups (status, source page, passage, when
checked) — processing/founding_year.py. Only adds columns; safe to run twice.

    python3 scripts/migrate_founding_year.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import text

from database.connection import engine

COLUMNS = {"founded_year_status": "VARCHAR(12)", "founded_year_source_url": "VARCHAR(1000)",
           "founded_year_evidence": "JSON", "founded_year_checked_at": "TIMESTAMP"}

if __name__ == "__main__":
    with engine.begin() as conn:
        conn.execute(text("SET lock_timeout = '10s'"))
        for name, kind in COLUMNS.items():
            conn.execute(text(f"ALTER TABLE startups ADD COLUMN IF NOT EXISTS {name} {kind}"))
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_startups_founded_year_status "
                          "ON startups (founded_year_status)"))
    print("startups: founding-year proof columns ok")
