"""
The one-pager tool's own door to the company GPT (templates/one_pager/cloud.py,
owner 9 Dec 2026: one-pagers and their two pictures go to ChatGPT, decks
included). No network: the service is a fake.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "templates" / "one_pager"))
import cloud  # noqa: E402


@pytest.fixture
def on(monkeypatch, tmp_path):
    monkeypatch.setattr(cloud, "_cfg", {"enabled": True, "url": "https://cloud.invalid/v1", "key": "k",
                                        "auth": "bearer", "model": "gpt-6-luna", "timeout": 5,
                                        "tasks": {"onepager_draft", "onepager_images"}})
    monkeypatch.setattr(cloud, "LOG", tmp_path / "calls.jsonl")
    sent = []

    def answer(content, finish="stop"):
        def fake(body):
            sent.append(body)
            return {"choices": [{"message": {"content": json.dumps(content)}, "finish_reason": finish}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 50}}
        monkeypatch.setattr(cloud, "_post", fake)
    return sent, answer, tmp_path


def test_switched_off_in_tests_whatever_env_says(monkeypatch):
    monkeypatch.setattr(cloud, "_cfg", None)            # read again: conftest set CLOUD_LLM_ENABLED=false
    assert not cloud.on("onepager_draft") and cloud.chat_json("s", "u", {}, 100) is None
    assert cloud.pick_images("X", "", Path("."), ["a.jpg"]) == {}


def test_text_goes_out_without_emails_and_is_logged_without_text(on):
    sent, answer, tmp = on
    answer({"claim": "Beton mit weniger CO2"})
    out = cloud.chat_json("system", "Kontakt: info@acme.example, +49 89 1234 5678. Beton.", {"type": "object"}, 1900,
                          ref="acme")
    assert out == {"claim": "Beton mit weniger CO2"}
    body = json.dumps(sent[0])
    assert "info@acme.example" not in body and "1234 5678" not in body and "[email]" in body
    assert sent[0]["max_completion_tokens"] >= 8000, "a whole one-pager plus thinking needs room"
    row = json.loads((tmp / "calls.jsonl").read_text())
    assert row["ok"] and row["tokens_in"] == 100 and "Beton" not in json.dumps(row)


def test_a_cut_off_answer_means_the_local_model(on):
    sent, answer, tmp = on
    answer({"claim": "x"}, finish="length")
    assert cloud.chat_json("s", "u", {"type": "object"}, 100) is None
    assert json.loads((tmp / "calls.jsonl").read_text())["error"] == "answer_cut_off"


def test_two_different_pictures_are_picked_by_number(on):
    from PIL import Image
    sent, answer, tmp = on
    folder = tmp / "assets"
    folder.mkdir()
    files = ["slide01_img1.jpg", "slide02_page.jpg", "slide02_img1.jpg"]
    for f in files:
        Image.new("RGB", (600, 400), "white").save(folder / f)
    # embedded images come before whole-slide renders: 1 = slide01_img1, 2 = slide02_img1, 3 = the render
    answer({"visual_solution": {"n": 2, "reason": "the device"},
            "visual_how_it_works": {"n": 2, "reason": "same again"}})
    picks = cloud.pick_images("Acme", "Beton", folder, files)
    assert picks == {"visual_solution": {"file": "slide02_img1.jpg", "reason": "the device"}}, \
        "the same picture is never used twice; the second slot stays for a person"
    images = [c for c in sent[0]["messages"][1]["content"] if c["type"] == "image_url"]
    assert len(images) == 3 and images[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    answer({"visual_solution": {"n": 0, "reason": "none fit"}, "visual_how_it_works": {"n": 9, "reason": "?"}})
    assert cloud.pick_images("Acme", "Beton", folder, files) == {}
