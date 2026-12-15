"""
A pasted partner email reaches the company GPT only stripped (reasoning/
strip_private.py, G3, owner 15 Dec 2026) — no model involved, so it works on a
server with no local model. No network: the service is a fake.
"""
import json

import pytest

from config import settings
from reasoning import cloud_llm, strip_private

EMAIL = ("Find startups which are suitable for Werner & Kollegen. Von: Dr. Anna Berg <anna.berg@dachser.com>, "
         "Tel. +49 8331 12345. Wir arbeiten mit der Bechtle AG und Siemens Energy zusammen. Wir suchen CO2-armen "
         "Beton für Hallen in der Schweiz. Grüße, Max Kühn, DACHSER SE, Thomas-Dachser-Str. 2, 87439 Kempten.")
SECRETS = ("Dachser", "DACHSER", "Werner & Kollegen", "Anna Berg", "Max Kühn", "Bechtle", "Siemens Energy",
           "anna.berg", "8331", "87439", "Kempten")


def test_partner_companies_people_and_contacts_are_stripped_and_come_back():
    sent, mapping, removed = strip_private.strip(EMAIL, partner=None)
    for s in SECRETS:
        assert s.lower() not in sent.lower(), s
    assert "CO2-armen Beton" in sent and "Schweiz" in sent, "the need itself stays"
    back = strip_private.restore("Für [PARTNER]: [COMPANY_1] und [PERSON_1]", mapping)
    assert "Dachser" in back and "[" not in back
    assert "anna.berg@dachser.com" in removed, "cut contact details count as private terms"


def test_a_free_mail_sender_is_not_taken_for_the_partner():
    sent, mapping, _ = strip_private.strip("Hallo, max.kuehn@gmail.com fragt nach Startups für Beton.", partner=None)
    assert "[PARTNER]" not in mapping and "gmail" not in sent.lower()


@pytest.fixture
def door(monkeypatch):
    monkeypatch.setattr(settings, "cloud_llm_enabled", True)
    monkeypatch.setattr(settings, "cloud_llm_base_url", "https://cloud.invalid/v1")
    monkeypatch.setattr(settings, "cloud_llm_api_key", "k")
    monkeypatch.setattr(settings, "llm_mode", "cloud")
    monkeypatch.setattr(cloud_llm, "_usage", lambda: {"at": 0, "usd": 0.0, "month": "", "notified": set()})
    monkeypatch.setattr(cloud_llm, "_record", lambda *a, **k: None)
    monkeypatch.setattr(cloud_llm, "partner_terms", lambda: [])
    sent = []

    def fake(url, headers, body, timeout):
        sent.append(body)
        return {"choices": [{"message": {"content": json.dumps({
            "areas": [{"title": "Low-carbon concrete for [PARTNER]", "summary": "Concrete with less CO2",
                       "keywords": ["beton"], "exclude_keywords": [], "industries": [], "tech_clusters": []}],
            "criteria": {"region": "DACH"}, "private_terms": ["[PARTNER]", "[PERSON_1]"]})},
            "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    monkeypatch.setattr(cloud_llm, "_post", fake)
    return sent


def test_the_partner_email_goes_out_only_stripped_and_the_answer_comes_back_whole(door):
    from reasoning.qwen_client import qwen_client
    out = qwen_client.breakdown_use_case(EMAIL, partner="DACHSER")
    body = json.dumps(door[0], ensure_ascii=False)
    for s in SECRETS:
        assert s.lower() not in body.lower(), s
    assert out["areas"][0]["title"] == "Low-carbon concrete for DACHSER"
    terms = out["private_terms"]
    assert "DACHSER" in terms and "Werner & Kollegen" in terms and "Dr. Anna Berg" in terms
    assert door[0]["model"] == settings.cloud_llm_model_smart


def test_without_the_partner_or_a_confirmation_nothing_goes(door):
    from reasoning.qwen_client import CloudOnlyFailure, qwen_client
    with pytest.raises(CloudOnlyFailure, match="partner_unknown|can't run"):
        qwen_client.breakdown_use_case(EMAIL)
    assert door == []

