"""
Creates the agent_actions table (the Review Inbox agent's "What ChatGPT did"
list, plans/AGENTIC_INBOX_PLAN.md A5). Safe to run more than once.

    python3 scripts/migrate_agent_actions.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database.connection import engine
from database.models import AgentAction, Base

if __name__ == "__main__":
    Base.metadata.create_all(bind=engine, tables=[AgentAction.__table__])
    print("agent_actions: ok")
