"""
G2 (15 Dec 2026): extraction fitted to the company GPT — whole pages per call,
one call that also says what each name is, and the stored excerpt around the
company. With the cloud off nothing changes. No network: the service is a fake.
"""
import json

import pytest

from config import settings
from reasoning import cloud_llm
from reasoning.qwen_client import excerpt_around, qwen_client


def test_piece_sizes_follow_who_extracts(monkeypatch):
    from ingestion import chunker
    assert chunker.extraction_chunk_size() == chunker.CHUNK_SIZE
    assert chunker.extraction_names_per_chunk(6) == 6
    monkeypatch.setattr(chunker, "_gpt_extracts", lambda: True)
    assert chunker.extraction_chunk_size() == settings.cloud_chunk_chars
    assert chunker.extraction_names_per_chunk(6) == settings.cloud_names_per_chunk
    page = "Startup Alpha baut Batterien. " * 400            # ~12,000 characters
    assert len(chunker.split_web_page(page, chunk_size=chunker.extraction_chunk_size())) <= 2


def test_the_excerpt_is_taken_around_the_company():
    text = "x" * 5000 + " Betonwerk Nord baut CO2-armen Beton. " + "y" * 5000
    ex = excerpt_around(text, "Betonwerk Nord", 2000)
    assert "Betonwerk Nord" in ex and len(ex) == 2000
    assert excerpt_around("short text", "Nope") == "short text"


@pytest.fixture
def gpt(monkeypatch):
    monkeypatch.setattr(settings, "cloud_llm_enabled", True)
    monkeypatch.setattr(settings, "cloud_llm_base_url", "https://cloud.invalid/v1")
    monkeypatch.setattr(settings, "cloud_llm_api_key", "k")
    monkeypatch.setattr(settings, "llm_mode", "cloud")
    monkeypatch.setattr(cloud_llm, "_usage", lambda: {"at": 0, "usd": 0.0, "month": "", "notified": set()})
    monkeypatch.setattr(cloud_llm, "_record", lambda *a, **k: None)
    monkeypatch.setattr(cloud_llm, "partner_terms", lambda: [])
    from reasoning import pseudonymize
    monkeypatch.setattr(pseudonymize, "_stored_names", lambda: ())
    sent = []

    def fake(url, headers, body, timeout):
        sent.append(body)
        item = {k: "" for k in ("one_liner", "description", "website", "industry", "sub_industry", "tech_cluster",
                                "country", "city", "address", "funding_stage", "funding_amount", "employee_count",
                                "contact_info", "published_date")}
        startups = [dict(item, name="Betonwerk Nord", founded_year=0, founders=[], tags=[],
                         entity_type="startup", name_is_stated=True),
                    dict(item, name="Ackermann Bau", founded_year=0, founders=[], tags=[],
                         entity_type="established_company", name_is_stated=True)]
        return {"choices": [{"message": {"content": json.dumps({"startups": startups})}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 3000, "completion_tokens": 200,
                          "prompt_tokens_details": {"cached_tokens": 2500}}}
    monkeypatch.setattr(cloud_llm, "_post", fake)
    return sent


def test_one_call_extracts_and_labels(gpt, monkeypatch):
    called = []
    monkeypatch.setattr(qwen_client, "label_entities", lambda *a, **k: called.append(1) or {})
    text = "Mit dem Bauunternehmen Ackermann Bau testet Betonwerk Nord aus Kiel CO2-armen Beton."
    out = qwen_client.extract_startups(text, chunk_kind="prose")
    assert called == [], "no second labelling call"
    by = {s["name"]: s for s in out}
    assert by["Betonwerk Nord"]["_entity"]["type"] == "startup"
    assert by["Ackermann Bau"]["_entity"]["type"] == "established_company"
    assert "entity_type" not in by["Betonwerk Nord"]
    body = gpt[0]
    assert body["model"] == settings.cloud_llm_model_fast
    assert "INCLUDE:" in body["messages"][0]["content"], "the rules sit in the cached system message"
    assert body["messages"][1]["content"].startswith("Text:\n")
    schema = body["response_format"]["json_schema"]
    assert schema["strict"] is True
    assert cloud_llm.last_usage()["cached"] == 2500
