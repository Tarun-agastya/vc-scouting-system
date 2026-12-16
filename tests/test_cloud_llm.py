"""
The cloud model's door (reasoning/cloud_llm.py, Dec 2026). It must stay
shut until data protection approves, and even then:

  - only through reasoning/cloud_llm.py — no other file calls a cloud model
  - a private task (the pasted partner email, pitch decks, outreach) never
    goes, whatever the settings say
  - a text naming a partner (or any use case's private term) is never sent
  - people's names go out as [PERSON_n] and come back as names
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



@pytest.fixture(autouse=True)
def _fresh_cloud_state(monkeypatch):
    """The cool-down and the budget counters are process-wide on purpose;
    every test starts rested and with nothing spent."""
    monkeypatch.setattr(cloud_llm, "_cooldown_until", 0.0)
    monkeypatch.setattr(cloud_llm, "_usage", lambda: {"at": 0, "usd": 0.0, "month": "", "notified": set()})
    monkeypatch.setattr(cloud_llm, "_notify_once", lambda *a, **k: None)

@pytest.fixture
def switched_on(monkeypatch):
    monkeypatch.setattr(settings, "cloud_llm_enabled", True)
    monkeypatch.setattr(settings, "cloud_llm_base_url", "https://cloud.invalid/v1")
    monkeypatch.setattr(settings, "cloud_llm_api_key", "pytest-key")
    monkeypatch.setattr(settings, "cloud_llm_tasks", "judge_fit,breakdown_use_case,outreach")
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
    from config import Settings
    assert Settings.model_fields["cloud_llm_enabled"].default is False
    assert Settings.model_fields["cloud_llm_tasks"].default == ""
    assert settings.cloud_llm_enabled is False      # conftest: no test reaches the real service
    assert not any(cloud_llm.routed(t) for t in cloud_llm.TASKS)
    with pytest.raises(cloud_llm.CloudUnavailable):
        cloud_llm.chat_json("judge_fit", "s", "u", {}, ref="PYTEST")


def test_private_tasks_never_go_even_when_listed(switched_on):
    assert cloud_llm.routed("judge_fit")
    # breakdown_use_case goes only stripped since G3 (tests/test_strip_private.py)
    assert "breakdown_use_case" in cloud_llm.STRIP_TASKS
    with pytest.raises(cloud_llm.CloudUnavailable, match="partner_unknown"):
        cloud_llm.chat_json("breakdown_use_case", "s", "Anfrage von ACME", {}, ref="PYTEST", benchmark=True)
    for task in ("outreach",):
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
    assert "info@acme.example" not in text and "1234 5678" not in text and "[EMAIL_1]" in text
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
    # judge_fit_batch passes no ref, so its log row couldn't be cleaned up as
    # PYTEST — and it would sit in the real call log (it did, 33 rows, 8 Dec).
    monkeypatch.setattr(cloud_llm, "_record", lambda *a, **k: None)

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
    # templates/one_pager/cloud.py: the one-pager tool must import nothing from
    # HubDrive (FORMAT.md §7), so it has its own door with the same rules
    # (owner, 9 Dec 2026: one-pagers to the company GPT, decks included).
    allowed = {ROOT / "reasoning" / "cloud_llm.py", ROOT / "config" / "__init__.py",
               ROOT / "scripts" / "bench_cloud_vs_local.py", ROOT / "templates" / "one_pager" / "cloud.py"}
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


# ── C1 (8 Dec 2026): partner guard and people's names ─────────────────────────

@pytest.fixture
def partners(monkeypatch):
    monkeypatch.setattr(cloud_llm, "partner_terms", lambda: ["DACHSER", "Petra Langer"])
    from reasoning import pseudonymize
    monkeypatch.setattr(pseudonymize, "_stored_names", lambda: ("Garry Lazovskis",))


def test_a_text_naming_a_partner_is_never_sent(switched_on, partners, db):
    from database.models import CloudLLMCall

    with pytest.raises(cloud_llm.CloudUnavailable, match="partner_term"):
        cloud_llm.chat_json("judge_fit", "system", "Need for Dachser: low-carbon concrete.",
                            {"type": "object"}, ref="PYTEST partner")
    assert switched_on == []
    row = db.query(CloudLLMCall).filter(CloudLLMCall.ref == "PYTEST partner").one()
    assert (row.ok, row.error, row.chars_sent) == (False, "partner_term", 0)


def test_partner_words_inside_other_words_do_not_block(partners):
    assert not cloud_llm.names_a_partner("Dachserien are not a partner")
    assert cloud_llm.names_a_partner("ein Auftrag von dachser.")


def test_when_the_partner_list_cannot_be_read_nothing_is_sent(switched_on, monkeypatch):
    def broken():
        raise RuntimeError("db down")
    monkeypatch.setattr(cloud_llm, "partner_terms", broken)
    with pytest.raises(cloud_llm.CloudUnavailable, match="partner_check_failed"):
        cloud_llm.chat_json("judge_fit", "s", "u", {}, ref="PYTEST")
    assert switched_on == []


def test_names_are_masked_going_out_and_restored_coming_back(switched_on, partners, monkeypatch, db):
    from database.models import CloudLLMCall

    def fake_post(url, headers, body, timeout):
        switched_on.append({"body": body})
        return {"choices": [{"message": {"content": json.dumps(
            {"founders": ["[PERSON_1]", "PERSON_2"], "reason": "Built by [PERSON_1]."})}}]}
    monkeypatch.setattr(cloud_llm, "_post", fake_post)

    out = cloud_llm.chat_json(
        "judge_fit", "system",
        "Astra Labs: Gründerin Anna Berg und Max Kühn. Dr. Vivien Karl advises; Garry Lazovskis invests. "
        "Lena Vogt runs sales.",
        {"type": "object"}, ref="PYTEST names", known_names=["Lena Vogt"], keep=["Astra Labs"])
    sent = json.dumps(switched_on[0]["body"], ensure_ascii=False)
    for name in ("Anna Berg", "Max Kühn", "Vivien Karl", "Garry Lazovskis", "Lena Vogt"):
        assert name not in sent, name
    assert "Astra Labs" in sent
    real = {"Anna Berg", "Max Kühn", "Vivien Karl", "Dr. Vivien Karl", "Garry Lazovskis", "Lena Vogt"}
    assert set(out["founders"]) <= real and out["reason"].split("by ")[1].rstrip(".") in real
    assert "PERSON" not in json.dumps(out)
    row = db.query(CloudLLMCall).filter(CloudLLMCall.ref == "PYTEST names").one()
    assert row.ok and row.names_masked >= 5      # the name recogniser may find one more form


def test_stored_founders_are_found_for_masking_and_the_search_guard(db):
    """Founders live in Startup.raw_data["founders"]; the Founder table is
    empty. Until 8 Dec 2026 the web-search guard read only the table and so
    blocked no founder name at all."""
    from processing import query_guard
    from reasoning.pseudonymize import load_stored_names

    names = load_stored_names(db)
    assert len(names) > 100
    query_guard._founders_cache = None
    folded = query_guard.founder_names(db)
    assert len(folded) > 100
    some = sorted(folded)[0]
    ok, reasons = query_guard.check(f"{some} startup", founders=folded)
    assert not ok and "a person's name" in reasons


def test_tests_leave_nothing_in_the_real_call_log(db):
    """The call log is the data-protection record of what left the Mac.
    With the cloud never set up, any row in it can only be a test's."""
    from config import Settings
    from database.models import CloudLLMCall
    real = Settings()                       # the real .env, not the test's switched-off copy
    if real.cloud_llm_base_url and real.cloud_llm_api_key:
        pytest.skip("the company GPT is set up here; real rows are expected")
    stray = db.query(CloudLLMCall).filter(~CloudLLMCall.ref.like("PYTEST%") | CloudLLMCall.ref.is_(None)).count()
    assert stray == 0, f"{stray} call-log row(s) not marked PYTEST"


def test_status_counts_what_left_and_what_was_kept_back(switched_on, partners, db):
    before = cloud_llm.status(db)
    cloud_llm.chat_json("judge_fit", "s", "Gründerin Anna Berg baut Beton.", {"type": "object"}, ref="PYTEST st1")
    with pytest.raises(cloud_llm.CloudUnavailable):
        cloud_llm.chat_json("judge_fit", "s", "Für DACHSER: Beton.", {"type": "object"}, ref="PYTEST st2")
    after = cloud_llm.status(db)
    d = {k: after["month"][k] - before["month"][k] for k in after["month"]}
    assert d["calls"] == 1 and d["failed"] == 0 and d["names_masked"] >= 1 and d["refused_partner"] == 1
    assert after["today"]["calls"] - before["today"]["calls"] == 1
    fit = next(t for t in after["tasks"] if t["task"] == "judge_fit")
    assert fit["routed"] and after["live"]
    assert "the partner's name" in after["never_sent"]
    assert "Anna Berg" not in json.dumps(after, ensure_ascii=False)


def test_emails_are_hidden_before_names_and_come_back_whole(switched_on, partners, monkeypatch, db):
    """Trial, 15 Dec 2026: "cedric.leppla@acyla-digital.de" had its name part
    swapped first, the domain went out, and the answer came back as
    "Cedric Leppla@acyla-digital.de". Contacts are now numbered placeholders,
    made before any name is swapped, and put back exactly."""
    from reasoning import pseudonymize
    monkeypatch.setattr(pseudonymize, "_stored_names", lambda: ("Cedric Leppla",))

    def fake_post(url, headers, body, timeout):
        switched_on.append({"body": body})
        return {"choices": [{"message": {"content": json.dumps({"contact_info": "[EMAIL_1]",
                                                                  "phone": "[PHONE_1]"})}}]}
    monkeypatch.setattr(cloud_llm, "_post", fake_post)
    out = cloud_llm.chat_json("judge_fit", "s", "Kontakt: Cedric Leppla, cedric.leppla@acyla-digital.de, "
                              "Tel. +49 831 1234567", {"type": "object"}, ref="PYTEST contacts")
    sent = json.dumps(switched_on[0]["body"], ensure_ascii=False)
    assert "acyla-digital" not in sent and "leppla" not in sent.lower() and "1234567" not in sent
    assert out == {"contact_info": "cedric.leppla@acyla-digital.de", "phone": "+49 831 1234567"}


def test_a_placeholder_left_in_an_extraction_is_never_a_value():
    from reasoning.qwen_client import _normalize_startup
    s = _normalize_startup({"name": "Acyla", "contact_info": "[email]", "city": "Kempten",
                            "description": "Built by [PERSON_2] in Kempten.", "founders": ["[PERSON_1]", "Anna Berg"]})
    assert s["contact_info"] in ("", None) and s["founders"] == ["Anna Berg"]
    assert "[PERSON" not in (s["description"] or "")


# ── The Review Inbox agent's door: chat_tools (plans/AGENTIC_INBOX_PLAN.md A1) ──

_TOOLS = [{"name": "search_web", "description": "search", "parameters": {"type": "object",
           "properties": {"query": {"type": "string"}}}},
          {"name": "decide", "description": "final", "parameters": {"type": "object",
           "properties": {"answer": {"type": "string"}}}}]


@pytest.fixture
def agent_door(monkeypatch, switched_on):
    """A scripted Responses API: each call returns the next of `script`."""
    monkeypatch.setattr(settings, "cloud_llm_tasks", "inbox_agent")
    sent, script = [], []

    def fake_post(url, headers, body, timeout):
        sent.append({"url": url, "body": json.loads(json.dumps(body))})
        return {"status": "completed", "output": script.pop(0),
                "usage": {"input_tokens": 100, "output_tokens": 20}}
    monkeypatch.setattr(cloud_llm, "_post", fake_post)
    return sent, script


def _call(name, args, cid="c1"):
    return {"type": "function_call", "name": name, "arguments": json.dumps(args), "call_id": cid}


def test_tool_results_are_masked_and_tool_arguments_get_real_values(agent_door):
    sent, script = agent_door
    script += [[_call("search_web", {"query": "Acme"})],
               [_call("search_web", {"query": "[PERSON_1] Acme", "x": 1}, "c2")],
               [_call("decide", {"answer": "founded by [PERSON_1], write to [EMAIL_1]"}, "c3")]]
    seen = []

    def run_tool(name, args):
        seen.append(args)
        return "Acme GmbH, founded by Vivien Karlsson. Kontakt: hallo@acme-pytest.example, +49 89 1234 5678"
    out = cloud_llm.chat_tools("inbox_agent", "sys", "Find Acme.", _TOOLS, run_tool, ref="PYTEST agent",
                               known_names=["Vivien Karlsson"], keep=["Acme"])
    everything = json.dumps([s["body"] for s in sent])
    assert "Vivien Karlsson" not in everything and "hallo@acme-pytest.example" not in everything
    assert "1234 5678" not in everything
    assert all(s["body"]["store"] is False for s in sent), "nothing is kept at the service"
    assert all(s["url"].endswith("/responses") for s in sent)
    assert seen[1]["query"] == "Vivien Karlsson Acme", "the tool gets the real name back"
    assert out["decision"]["answer"] == "founded by Vivien Karlsson, write to hallo@acme-pytest.example"
    assert out["turns"] == 3 and [s["tool"] for s in out["steps"]] == ["search_web", "search_web"]
    assert out["usd"] > 0


def test_the_conversation_stops_at_max_turns(agent_door):
    sent, script = agent_door
    script += [[_call("search_web", {"query": f"q{i}"}, f"c{i}")] for i in range(3)]
    out = cloud_llm.chat_tools("inbox_agent", "sys", "go", _TOOLS, lambda n, a: "nothing",
                               max_turns=3, ref="PYTEST agent")
    assert out["decision"] is None and len(sent) == 3


def test_a_partner_term_in_a_tool_result_stops_and_sends_nothing_more(agent_door, monkeypatch):
    sent, script = agent_door
    monkeypatch.setattr(cloud_llm, "partner_terms", lambda: ["pytestpartnerco"])
    script += [[_call("search_web", {"query": "Acme"})], [_call("decide", {"answer": "x"}, "c2")]]
    with pytest.raises(cloud_llm.CloudUnavailable, match="partner_term"):
        cloud_llm.chat_tools("inbox_agent", "sys", "go", _TOOLS,
                             lambda n, a: "Acme works with PytestPartnerCo on logistics", ref="PYTEST agent")
    assert len(sent) == 1, "the page naming the partner never went out"


def test_off_means_nothing_is_sent(monkeypatch):
    sent = []
    monkeypatch.setattr(cloud_llm, "_post", lambda *a, **k: sent.append(1))
    with pytest.raises(cloud_llm.CloudUnavailable):
        cloud_llm.chat_tools("inbox_agent", "sys", "go", _TOOLS, lambda n, a: "")
    assert sent == []


def test_a_stored_placeholder_is_not_a_partner_term(db):
    """16 Dec: a breakdown stored the stripping placeholder "PARTNER" as a
    private term; the guard then refused 47 inbox questions whose pages said
    "partner". Placeholders name no one and are dropped; real terms stay."""
    from database.models import UseCase
    from tests.conftest import PREFIX
    u = UseCase(title=f"{PREFIX} guard", partner="Pytestpartnerco",
                breakdown={"private_terms": ["PARTNER", "[COMPANY_2]", "Petra Pytestlanger"]})
    db.add(u)
    db.commit()
    try:
        cloud_llm._partner_cache = (0, None)
        terms = cloud_llm.partner_terms()
        assert "Pytestpartnerco" in terms and "Petra Pytestlanger" in terms
        assert "PARTNER" not in terms and "[COMPANY_2]" not in terms
        assert not cloud_llm.names_a_partner("Our partners include several universities.", terms)
    finally:
        db.delete(u)
        db.commit()
        cloud_llm._partner_cache = (0, None)
