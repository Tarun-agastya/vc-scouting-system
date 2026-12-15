"""
Every public model task goes through reasoning/cloud_llm.py (plan C2, 8 Dec
2026):

  - switched off (the default), the cloud is never called and the local
    model answers exactly as before;
  - switched on for a task, the cloud answers and the local model is never
    called — and the answer still goes through the same checks;
  - nothing outside reasoning/qwen_client.py talks to the local model
    directly, so no new call can skip the routing.

No real model, no network: both sides are fakes.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from config import settings
from reasoning import cloud_llm
from reasoning.qwen_client import qwen_client

REAL_NOTIFY = cloud_llm._notify_once          # before any fixture swaps it out

ROOT = Path(__file__).resolve().parent.parent

TEXT = ("Betonwerk Nord aus Hamburg entwickelt CO2-armen Beton. Gründerin Anna Berg und Max Kühn "
        "haben 2021 gegründet.")

# One plausible answer per task, used by whichever side is asked.
ANSWERS = {
    "extract_startups": {"startups": [{"name": "Betonwerk Nord", "description": "CO2-armer Beton",
                                       "city": "Hamburg", "founders": ["[PERSON_1]"]}]},
    "label_entities": {"labels": [{"name": "Betonwerk Nord", "entity_type": "startup", "name_is_stated": True}]},
    "recheck_record": {"identity_match": True, "summary": "ok", "unsupported_fields": [],
                       "contradicted_fields": []},
    "classify_startup": {"industry": None, "tech_cluster": None, "business_model": "B2B"},
    "web_verify_record": {"identity_match": True, "summary": "ok", "findings": []},
    "site_strategy": {"profiles": [{"url_pattern": "/", "page_shape": "x", "text_extraction": "x",
                                    "chunking": "x", "needs_render": False, "paginate": False,
                                    "follow_detail_links": False, "bypass_candidate_filter": False,
                                    "confidence": "low", "reason": "r"}]},
    "adjudicate": {"verdict": "different_company", "confidence": "high", "key_signal": "s",
                   "reasoning": "r"},
    "research_review": {"choice": "current", "confidence": "low", "reasoning": "r", "source_url": ""},
    "regional_enrich": {"identity_match": True, "summary": "ok", "findings": []},
}
LOCAL_TAG = "local-answer"


class FakeLocal:
    """Stands in for every Ollama client; answers by the schema it is given."""
    def __init__(self, log):
        self.log = log

    def chat(self, **kw):
        self.log.append(kw)
        fmt = kw.get("format")
        if not fmt:
            return {"message": {"content": LOCAL_TAG}}
        props = set((fmt.get("properties") or {}).keys())
        for ans in ANSWERS.values():
            if props == set(ans):
                return {"message": {"content": json.dumps(ans)}}
        return {"message": {"content": json.dumps(from_schema(fmt))}}


def from_schema(schema):
    """The smallest answer that fits a JSON schema."""
    t = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object":
        return {k: from_schema(v) for k, v in (schema.get("properties") or {}).items()}
    if t == "array":
        return [from_schema(schema["items"])] * schema.get("minItems", 0)
    return {"string": "x", "boolean": True, "integer": 0, "number": 0}.get(t, "x")



@pytest.fixture(autouse=True)
def _fresh_cloud_state(monkeypatch):
    """The cool-down and the budget counters are process-wide on purpose;
    every test starts rested and with nothing spent."""
    monkeypatch.setattr(cloud_llm, "_cooldown_until", 0.0)
    monkeypatch.setattr(cloud_llm, "_usage", lambda: {"at": 0, "usd": 0.0, "month": "", "notified": set()})
    monkeypatch.setattr(cloud_llm, "_notify_once", lambda *a, **k: None)

@pytest.fixture
def fakes(monkeypatch):
    local_calls, cloud_calls = [], []
    fake = FakeLocal(local_calls)
    for attr in ("_client", "_extract_client", "_verify_client", "_web_verify_client",
                 "_classify_client", "_site_strategy_client"):
        monkeypatch.setattr(qwen_client, attr, lambda fake=fake: fake)

    def fake_post(url, headers, body, timeout):
        task = (body.get("response_format") or {}).get("json_schema", {}).get("name", "explain_review")
        cloud_calls.append({"task": task, "body": body})
        if task == "extract_startups":
            # answer with the placeholder that stands for the founder in what was sent
            import re
            ph = re.search(r"Gründerin (\[PERSON_\d+\])", body["messages"][1]["content"]).group(1)
            ans = json.loads(json.dumps(ANSWERS[task]))
            ans["startups"][0]["founders"] = [ph]
            content = json.dumps(ans)
        elif task in ANSWERS:
            content = json.dumps(ANSWERS[task])
        elif body.get("response_format"):
            content = json.dumps(from_schema(body["response_format"]["json_schema"]["schema"]))
        else:
            content = "cloud explanation of [PERSON_1]"
        return {"choices": [{"message": {"content": content}}]}
    monkeypatch.setattr(cloud_llm, "_post", fake_post)
    monkeypatch.setattr(cloud_llm, "_record", lambda *a, **k: None)
    monkeypatch.setattr(cloud_llm, "partner_terms", lambda: ["DACHSER"])
    from reasoning import pseudonymize
    monkeypatch.setattr(pseudonymize, "_stored_names", lambda: ())
    return SimpleNamespace(local=local_calls, cloud=cloud_calls)


def switch_on(monkeypatch, tasks):
    monkeypatch.setattr(settings, "cloud_llm_enabled", True)
    monkeypatch.setattr(settings, "cloud_llm_base_url", "https://cloud.invalid/v1")
    monkeypatch.setattr(settings, "cloud_llm_api_key", "pytest-key")
    monkeypatch.setattr(settings, "cloud_llm_tasks", ",".join(tasks))


def _record():
    return SimpleNamespace(id="PYTEST-1", name="Betonwerk Nord", short_description="CO2-armer Beton",
                           description=TEXT, industry="Construction", raw_data={"founders": ["Anna Berg"]})


def run_task(task):
    """Call the real entry point for one task; returns its answer."""
    rec = _record()
    if task == "extract_startups":
        return qwen_client.extract_startups(TEXT, chunk_kind="prose")
    if task == "label_entities":
        return qwen_client.label_entities(TEXT, ["Betonwerk Nord"])
    if task == "recheck_record":
        return qwen_client.recheck_record(f"Record: Betonwerk Nord\n{TEXT}", known_names=["Anna Berg"],
                                          keep=["Betonwerk Nord"])
    if task == "judge_entity":
        return qwen_client.judge_entity("Betonwerk Nord", TEXT, founders=["Anna Berg"])
    if task == "classify_startup":
        return qwen_client.classify_startup("Betonwerk Nord", "CO2-armer Beton", TEXT)
    if task == "web_verify_record":
        return qwen_client.web_verify_record(f"Record: Betonwerk Nord\n{TEXT}")
    if task == "site_strategy":
        return qwen_client.decide_site_strategy("https://example.org/", {}, {}, "/")
    if task == "adjudicate":
        from processing.dedup_adjudicator import adjudicate_pair
        return adjudicate_pair(rec, rec)
    if task == "research_review":
        from processing.review_researcher import research_field_group
        return research_field_group(rec, "city", "Hamburg", ["Hamburg", "Berlin"],
                                    [{"title": "t", "url": "https://example.org", "content": "Hamburg"}])
    if task == "regional_enrich":
        from regional.enrich import _verify_sync
        return _verify_sync(f"Company: Betonwerk Nord\n{TEXT}")
    if task == "explain_review":
        return qwen_client.generate(f"Explain this review. {TEXT}", task="explain_review", ref="PYTEST")
    raise AssertionError(task)


WIRED = ["extract_startups", "label_entities", "recheck_record", "judge_entity", "classify_startup",
         "web_verify_record", "site_strategy", "adjudicate", "research_review", "regional_enrich",
         "explain_review"]


@pytest.mark.parametrize("task", WIRED)
def test_switched_off_nothing_goes_out(task, fakes):
    run_task(task)
    assert fakes.cloud == [], f"{task} reached the cloud with the switch off"
    assert fakes.local, f"{task} did not ask the local model"


@pytest.mark.parametrize("task", WIRED)
def test_listed_but_master_switch_off_stays_local(task, fakes, monkeypatch):
    switch_on(monkeypatch, WIRED)
    monkeypatch.setattr(settings, "cloud_llm_enabled", False)
    run_task(task)
    assert fakes.cloud == []


@pytest.mark.parametrize("task", WIRED)
def test_switched_on_the_cloud_answers_and_the_local_model_is_not_asked(task, fakes, monkeypatch):
    # extraction labels its names in a second call; both are listed so the
    # whole step runs in the cloud
    switch_on(monkeypatch, [task, "label_entities"] if task == "extract_startups" else [task])
    out = run_task(task)
    assert [c["task"] for c in fakes.cloud][:1] == [task]
    assert fakes.local == [], f"{task} asked the local model although the cloud answered"
    sent = json.dumps(fakes.cloud[0]["body"], ensure_ascii=False)
    assert "Anna Berg" not in sent and "Max Kühn" not in sent, "a person's name went out"
    assert out is not None


def test_cloud_extraction_still_goes_through_the_local_checks(fakes, monkeypatch):
    switch_on(monkeypatch, ["extract_startups", "label_entities"])
    startups = qwen_client.extract_startups(TEXT, chunk_kind="prose")
    assert [s["name"] for s in startups] == ["Betonwerk Nord"]
    s = startups[0]
    assert s["founders"] == ["Anna Berg"], "placeholder not turned back into the name"
    assert s["_source_excerpt"] == TEXT[:2000] and s["_entity"]["type"] == "startup"


def test_a_cloud_failure_falls_back_to_the_local_model(fakes, monkeypatch):
    switch_on(monkeypatch, ["classify_startup"])

    def boom(*a, **k):
        raise TimeoutError()
    monkeypatch.setattr(cloud_llm, "_post", boom)
    out = qwen_client.classify_startup("Betonwerk Nord", "CO2-armer Beton", TEXT)
    assert out["business_model"] == "B2B" and fakes.local


def test_a_partner_name_keeps_the_call_local(fakes, monkeypatch):
    switch_on(monkeypatch, ["web_verify_record"])
    qwen_client.web_verify_record("Record: Betonwerk Nord, supplier of DACHSER.")
    assert fakes.cloud == [] and fakes.local


def test_the_adjudicator_reports_which_model_decided(fakes, monkeypatch):
    from processing.dedup_adjudicator import adjudicate_pair
    rec = _record()
    assert adjudicate_pair(rec, rec)["model"] != settings.cloud_llm_model
    switch_on(monkeypatch, ["adjudicate"])
    assert adjudicate_pair(rec, rec)["model"] == settings.cloud_llm_model_smart, "the model that answered"


def test_nothing_outside_qwen_client_calls_the_local_model_directly():
    """A direct Ollama chat call would skip the cloud routing — and with it
    the decision of which model may see what. Allowed: qwen_client itself,
    the embedder (vectors, always local), the isolated one-pager tool and
    the hand-run model trials under scripts/."""
    allowed = {ROOT / "reasoning" / "qwen_client.py", ROOT / "embeddings" / "embedder.py"}
    bad = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if (rel.parts[0] in ("venv", ".venv", "node_modules", "tests", "scripts")
                or "site-packages" in rel.parts or rel.parts[:2] == ("templates", "one_pager")
                or path in allowed):
            continue
        src = path.read_text(errors="ignore")
        for needle in ("._client().chat(", "_extract_client().chat(", "_verify_client().chat(",
                       "ollama.Client(", "ollama.chat(", "/api/chat"):
            if needle in src:
                bad.append(f"{rel}: {needle}")
    assert not bad, bad


# ── C3 (Dec 2026): GPU lock, side by side, budget, cool-down, rate limits ─────

class _HTTP429(Exception):
    def __init__(self, retry_after="0"):
        super().__init__("429")
        self.response = SimpleNamespace(status_code=429, headers={"Retry-After": retry_after})


def _spent(monkeypatch, usd):
    monkeypatch.setattr(cloud_llm, "_usage", lambda: {"at": 0, "usd": usd, "month": "", "notified": set()})


def test_tiers_and_the_budget_choose_the_model(monkeypatch):
    """G0 (owner, 15 Dec 2026): volume work on the fast model, judgement on the
    smart one; from 80% of the month's $60 the smart tier runs on the fast model."""
    monkeypatch.setattr(settings, "cloud_llm_model_fast", "gpt-6-luna")
    monkeypatch.setattr(settings, "cloud_llm_model_smart", "gpt-6.1-sol")
    _spent(monkeypatch, 10.0)
    assert cloud_llm.model_for("extract_startups") == "gpt-6-luna"
    assert cloud_llm.model_for("adjudicate") == "gpt-6.1-sol"
    _spent(monkeypatch, 48.0)
    assert cloud_llm.budget_level() == "downgrade" and cloud_llm.model_for("adjudicate") == "gpt-6-luna"


def test_the_cost_of_a_call_counts_cached_input_cheaper():
    assert round(cloud_llm.cost_usd("gpt-6.1-sol", 10_000, 0, 1_000), 6) == round((10_000 * 2 + 1_000 * 10) / 1e6, 6)
    assert round(cloud_llm.cost_usd("gpt-6.1-sol", 10_000, 8_000, 1_000), 6) == round((2_000 * 2 + 8_000 * 0.10 + 1_000 * 10) / 1e6, 6)
    # an unknown model is priced at the dearest known one
    assert cloud_llm.cost_usd("gpt-9-mystery", 1_000_000, 0, 0) == 2.0


def test_at_the_budget_background_work_pauses_and_people_still_get_answers(fakes, monkeypatch):
    from processing import actor
    switch_on(monkeypatch, ["classify_startup", "judge_fit"])
    _spent(monkeypatch, settings.cloud_llm_monthly_usd)
    assert cloud_llm.budget_level() == "pause"
    assert not cloud_llm.routed("classify_startup"), "a background job pauses"
    with pytest.raises(cloud_llm.CloudUnavailable, match="budget_paused"):
        cloud_llm.chat_json("classify_startup", "s", "u", {}, benchmark=True)
    with actor.acting_as("pytest-member@example.invalid"):
        assert cloud_llm.routed("judge_fit"), "what a person starts still runs"
        assert cloud_llm.model_for("judge_fit") == settings.cloud_llm_model_fast
        cloud_llm.chat_json("judge_fit", "s", "u", {"type": "object"}, benchmark=True)
    assert fakes.cloud[-1]["body"]["model"] == settings.cloud_llm_model_fast


def test_when_the_spend_cannot_be_read_nothing_is_spent(monkeypatch):
    switch_on(monkeypatch, ["classify_startup"])

    def broken():
        raise RuntimeError("db down")
    monkeypatch.setattr(cloud_llm, "_usage", broken)
    assert cloud_llm.budget_level() == "pause" and not cloud_llm.routed("classify_startup")


def test_each_budget_mark_is_mailed_once(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setattr(cloud_llm, "_notify_once", REAL_NOTIFY)
    monkeypatch.setattr(cloud_llm, "_repo_file", lambda *p: str(tmp_path / p[-1]))
    monkeypatch.setattr(cloud_llm, "_send_budget_mail", lambda *a: sent.append(a[0]))
    monkeypatch.setattr(cloud_llm.threading, "Thread",
                        lambda target, args, daemon: type("T", (), {"start": lambda self: target(*args)})())
    monkeypatch.setattr(cloud_llm, "_budget_cache", {"at": 0, "usd": 0.0, "month": "2026-12", "notified": set()})
    for _ in range(3):
        cloud_llm._notify_once("downgrade", 49.0, 60.0)
    cloud_llm._notify_once("pause", 60.5, 60.0)
    assert sent == ["downgrade", "pause"]


def test_strict_schemas_close_every_object():
    s = cloud_llm.strictify({"type": "object", "properties": {
        "a": {"type": "string"}, "b": {"type": "array", "minItems": 1,
                                       "items": {"type": "object", "properties": {"x": {"type": "integer"}}}}},
        "required": ["a"]})
    assert s["additionalProperties"] is False and s["required"] == ["a", "b"]
    assert "minItems" not in s["properties"]["b"]
    assert s["properties"]["b"]["items"]["additionalProperties"] is False


def test_a_failure_rests_the_cloud_so_the_next_steps_take_the_gpu_lock(fakes, monkeypatch):
    from processing.gpu_lock import gpu_for, gpu_lock
    switch_on(monkeypatch, ["classify_startup"])
    assert gpu_for("classify_startup") is not gpu_lock

    def boom(*a, **k):
        raise TimeoutError()
    monkeypatch.setattr(cloud_llm, "_post", boom)
    qwen_client.classify_startup("Betonwerk Nord", "CO2-armer Beton", TEXT)
    assert cloud_llm.cooling_down() and not cloud_llm.routed("classify_startup")
    assert gpu_for("classify_startup") is gpu_lock


def test_rate_limited_once_waits_and_retries_once(fakes, monkeypatch):
    switch_on(monkeypatch, ["classify_startup"])
    calls, slept = [], []

    def flaky(url, headers, body, timeout):
        calls.append(1)
        if len(calls) == 1:
            raise _HTTP429("3")
        return {"choices": [{"message": {"content": json.dumps(ANSWERS["classify_startup"])}}]}
    monkeypatch.setattr(cloud_llm, "_post", flaky)
    monkeypatch.setattr(cloud_llm.time, "sleep", lambda s: slept.append(s))
    out = qwen_client.classify_startup("Betonwerk Nord", "CO2-armer Beton", TEXT)
    assert out["business_model"] == "B2B" and len(calls) == 2 and slept == [3.0]
    assert fakes.local == [] and not cloud_llm.cooling_down()


def test_rate_limited_twice_falls_back_and_never_storms(fakes, monkeypatch):
    switch_on(monkeypatch, ["classify_startup"])
    calls = []

    def always_429(*a, **k):
        calls.append(1)
        raise _HTTP429("60")
    monkeypatch.setattr(cloud_llm, "_post", always_429)
    slept = []
    monkeypatch.setattr(cloud_llm.time, "sleep", lambda s: slept.append(s))
    qwen_client.classify_startup("Betonwerk Nord", "CO2-armer Beton", TEXT)
    assert len(calls) == 2 and slept == [10.0], "waits at most 10 s, once"
    assert fakes.local and cloud_llm.cooling_down()


def test_side_by_side_only_when_the_cloud_does_the_work(monkeypatch):
    import threading
    seen = []

    def work(i):
        seen.append(threading.current_thread().name)
        if i == 3:
            raise ValueError("bad chunk")
        return i * 10

    out = cloud_llm.map_ordered(("extract_startups",), work, range(6))
    assert [r for ok, r in out if ok] == [0, 10, 20, 40, 50] and isinstance(out[3][1], ValueError)
    assert set(seen) == {threading.current_thread().name}, "switched off: one at a time, here"

    seen.clear()
    switch_on(monkeypatch, ["extract_startups"])
    out = cloud_llm.map_ordered(("extract_startups",), work, range(6))
    assert [r for ok, r in out if ok] == [0, 10, 20, 40, 50], "order is kept"
    assert all(n.startswith("cloud") for n in seen)


def test_a_step_with_one_local_task_keeps_the_gpu_lock(monkeypatch):
    from processing.gpu_lock import gpu_for, gpu_lock
    switch_on(monkeypatch, ["extract_startups"])
    assert gpu_for("extract_startups") is not gpu_lock
    assert gpu_for("extract_startups", "label_entities") is gpu_lock
    assert gpu_for("breakdown_use_case") is gpu_lock


# ── G1 (15 Dec 2026): cloud mode — no local model, ever ────────────────────

def test_cloud_mode_lists_every_public_job_and_never_asks_the_local_model(fakes, monkeypatch):
    switch_on(monkeypatch, [])                      # nothing listed …
    monkeypatch.setattr(settings, "llm_mode", "cloud")   # … but cloud mode covers every public job
    for task in WIRED:
        assert cloud_llm.routed(task), task
    assert not cloud_llm.routed("outreach")
    assert cloud_llm.routed("breakdown_use_case") and "breakdown_use_case" in cloud_llm.STRIP_TASKS, \
        "the partner email goes, but only stripped inside the door"
    out = run_task("classify_startup")
    assert out and fakes.local == []


def test_cloud_mode_retries_then_fails_visibly_without_a_local_answer(fakes, monkeypatch):
    from reasoning.qwen_client import CloudOnlyFailure, QwenClient
    switch_on(monkeypatch, [])
    monkeypatch.setattr(settings, "llm_mode", "cloud")
    monkeypatch.setattr(QwenClient, "CLOUD_RETRY_WAITS", (0, 0, 0))
    calls = []

    def down(*a, **k):
        calls.append(1)
        raise TimeoutError()
    monkeypatch.setattr(cloud_llm, "_post", down)
    with pytest.raises(CloudOnlyFailure):
        qwen_client.classify_startup("Betonwerk Nord", "CO2-armer Beton", TEXT)
    assert len(calls) == 4 and fakes.local == [], "4 tries, never the local model"


def test_cloud_mode_has_no_gpu_queue(monkeypatch):
    from processing.gpu_lock import gpu_for, gpu_lock
    from processing.scout_controller import scout_controller
    monkeypatch.setattr(settings, "llm_mode", "cloud")
    assert gpu_for("breakdown_use_case") is not gpu_lock and scout_controller.gpu_mutex is not gpu_lock
    monkeypatch.setattr(settings, "llm_mode", "hybrid")
    assert scout_controller.gpu_mutex is gpu_lock


def test_cloud_mode_needs_a_task_name(monkeypatch):
    from reasoning.qwen_client import CloudOnlyFailure
    switch_on(monkeypatch, [])
    monkeypatch.setattr(settings, "llm_mode", "cloud")
    with pytest.raises(CloudOnlyFailure, match="no task name"):
        qwen_client.generate("free text with no task")
