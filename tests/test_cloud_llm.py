"""
The cloud model's door (reasoning/cloud_llm.py, Dec 2026). It must stay
shut until data protection approves, and even then:

  - only through reasoning/cloud_llm.py — no other file calls a cloud model
  - a private task (the pasted partner email, pitch decks, outreach) never
    goes, whatever the settings say
  - emails and phone numbers are cut out before anything is sent
  - each call is recorded without its text
  - any failure falls back to the local model
"""
import ast
import json
from pathlib import Path

import pytest

from config import settings
from reasoning import cloud_llm

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _schema():
    from database.connection import init_db
    init_db()


@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setattr(settings, "cloud_llm_enabled", True)
    monkeypatch.setattr(settings, "cloud_llm_base_url", "https://cloud.invalid/v1")
    monkeypatch.setattr(settings, "cloud_llm_api_key", "pytest-key")
    monkeypatch.setattr(settings, "cloud_llm_tasks", "judge_fit,breakdown_use_case,onepager_draft")
    sent = []

    def fake_post(url, headers, body, timeout):
        sent.append({"url": url, "headers": headers, "body": body})
        return {"choices": [{"message": {"content": json.dumps({"judgements": []})}}]}
    monkeypatch.setattr(cloud_llm, "_post", fake_post)
    yield sent
    from database.connection import SessionLocal
    from database.models import CloudLLMCall
    db = SessionLocal()
    db.query(CloudLLMCall).filter(CloudLLMCall.ref.like("PYTEST%")).delete(synchronize_session=False)
    db.commit()
    db.close()


def test_off_by_default():
    assert settings.cloud_llm_enabled is False
    assert not any(cloud_llm.routed(t) for t in cloud_llm.TASKS)
    with pytest.raises(cloud_llm.CloudUnavailable):
        cloud_llm.chat_json("judge_fit", "s", "u", {}, ref="PYTEST")


def test_private_tasks_never_go_even_when_listed(switched_on):
    assert cloud_llm.routed("judge_fit")
    for task in ("breakdown_use_case", "onepager_draft", "outreach"):
        assert not cloud_llm.routed(task)
        with pytest.raises(cloud_llm.CloudUnavailable, match="private"):
            cloud_llm.chat_json(task, "s", "u", {}, ref="PYTEST", benchmark=True)
    assert switched_on == []


def test_a_call_is_redacted_and_recorded_without_its_text(switched_on, db):
    from database.models import CloudLLMCall

    cloud_llm.chat_json("judge_fit", "system", "Kontakt info@acme.example, Tel. +49 89 1234 5678. Beton.",
                        {"type": "object"}, ref="PYTEST fit")
    sent = switched_on[0]
    text = json.dumps(sent["body"])
    assert "info@acme.example" not in text and "1234 5678" not in text and "[email]" in text
    assert sent["headers"] == {"Authorization": "Bearer pytest-key"}
    assert sent["url"] == "https://cloud.invalid/v1/chat/completions"
    row = db.query(CloudLLMCall).filter(CloudLLMCall.ref == "PYTEST fit").one()
    assert (row.task, row.ok, row.by) == ("judge_fit", True, "HubDrive (automatic)")
    assert not any("Beton" in str(getattr(row, c.name)) for c in CloudLLMCall.__table__.columns)


def test_a_cloud_failure_falls_back_to_the_local_model(switched_on, monkeypatch):
    from reasoning.qwen_client import qwen_client

    def boom(*a, **k):
        raise TimeoutError("slow")
    monkeypatch.setattr(cloud_llm, "_post", boom)

    class Local:
        def chat(self, **kw):
            return {"message": {"content": json.dumps({"judgements": [{"n": 1, "fit": "weak"}]})}}
    monkeypatch.setattr(qwen_client, "_verify_client", lambda: Local())
    out = qwen_client.judge_fit_batch("Need", "Summary", [{"n": 1, "name": "PYTEST X", "text": "t"}])
    assert out["judgements"][0]["fit"] == "weak"


def test_the_pasted_email_is_never_given_to_the_cloud(switched_on, monkeypatch):
    from reasoning.qwen_client import qwen_client

    class Local:
        def chat(self, **kw):
            return {"message": {"content": json.dumps({"areas": [], "criteria": {}, "private_terms": []})}}
    monkeypatch.setattr(qwen_client, "_verify_client", lambda: Local())
    qwen_client.breakdown_use_case("Anfrage von ACME, Max Mustermann, max@acme.example")
    assert switched_on == [], "breakdown_use_case is private even when listed"


def test_only_the_gate_talks_to_a_cloud_model():
    """No other file builds a chat-completions call, reads the key, or
    imports a cloud model SDK. (scripts/trial_cloud_vs_local.py and
    bench_cloud_models.py are the Jul 2026 model trials: raw HTTP to Anthropic,
    run by hand only, never imported by the app.)"""
    allowed = {ROOT / "reasoning" / "cloud_llm.py", ROOT / "config" / "__init__.py",
               ROOT / "scripts" / "bench_cloud_vs_local.py"}
    bad = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if rel.parts[0] in ("venv", ".venv", "node_modules", "tests") or "site-packages" in rel.parts or path in allowed:
            continue
        src = path.read_text(errors="ignore")
        if "chat/completions" in src or "cloud_llm_api_key" in src:
            bad.append(f"{rel} calls a cloud model itself")
        try:
            tree = ast.parse(src)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            if any(n.split(".")[0] in ("openai", "anthropic", "azure") for n in names):
                bad.append(f"{rel} imports {names}")
    assert not bad, bad
