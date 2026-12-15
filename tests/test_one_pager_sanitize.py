"""
What may leave the Mac from a pitch deck (templates/one_pager/sanitize.py,
owner 9 Dec 2026): the uploader says whether the deck holds sensitive data and
what to remove; those parts go to the company GPT as placeholders and come
back as the real values. No network, no model: the finders are fakes.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "templates" / "one_pager"))
import cloud  # noqa: E402
import sanitize as S  # noqa: E402

DECK = ("Swiftron — B2B Transaction Foundation Model. Gründer Pit Ogermann und Timo Schlegel. "
        "Pilot mit Bechtle AG, Konkurrenz: Blue Yonder. 11,6x ROI bei 30k € ACV, Bewertung 12 Mio. €. "
        "Precision:\n27\n% vs. XGBoost. Kontakt: pit@swiftron.example, +49 89 1234 5678, "
        "Musterstraße 12, 80331 München.")


def names(text, startup):
    return {"people": ["Pit Ogermann", "Timo Schlegel"], "companies": ["Bechtle AG", "Blue Yonder", "ROI"]}


@pytest.fixture(autouse=True)
def _fresh_cloud():
    cloud._redactor, cloud._off_reason = None, None
    yield
    cloud._redactor, cloud._off_reason = None, None


def test_the_answer_is_read_and_no_answer_means_no_cloud():
    assert S.Choice.parse(None) is None and S.Choice.parse("") is None and S.Choice.parse("{nonsense") is None
    assert S.Choice.parse('{"people": false}') is None, "an empty choice is not an answer"
    assert S.Choice.parse("none").nothing_sensitive
    c = S.Choice.parse('{"figures": true, "other": "the valuation"}')
    assert c.figures and not c.people and c.other == "the valuation"


def test_chosen_parts_never_go_out_and_come_back_in_the_answer():
    r = S.Redactor(S.Choice(people=True, figures=True, companies=True, other="Bewertung 12 Mio. €"), startup="Swiftron")
    r.learn(DECK, find_names=names)
    sent = r.mask(DECK)
    for secret in ("Pit Ogermann", "Timo Schlegel", "Bechtle AG", "Blue Yonder", "30k", "11,6x", "12 Mio",
                   "27", "pit@swiftron.example", "1234 5678", "Musterstraße 12", "80331"):
        assert secret not in sent, secret
    assert "Swiftron" in sent, "the startup's own name stays"
    assert "ROI" in sent, "an abbreviation is not a company"
    answer = {"usp": "Gegründet von [PERSON_1]; ROI von [FIGURE_1] bei [FIGURE_2] € ACV; Pilot mit [COMPANY_1]."}
    back = r.unmask(answer)["usp"]
    assert "[" not in back and "Pit Ogermann" in back and "Bechtle AG" in back and "30k" in back


def test_nothing_sensitive_still_cuts_contact_details():
    r = S.Redactor(S.Choice(nothing_sensitive=True), startup="Swiftron").learn(DECK)
    sent = r.mask(DECK)
    assert "Pit Ogermann" in sent and "30k" in sent
    assert "pit@swiftron.example" not in sent and "1234 5678" not in sent and "Musterstraße 12" not in sent


def test_a_placeholder_that_stands_for_nothing_is_reported():
    r = S.Redactor(S.Choice(figures=True), startup="Swiftron").learn(DECK)
    out = r.unmask("Umsatz [FIGURE_99] €")
    assert out == "Umsatz [FIGURE_99] €" and r.unresolved == ["[FIGURE_99]"]


def test_typed_words_are_removed_literally_without_any_model():
    """G3 (15 Dec 2026): no local model on the server to interpret a request,
    so the box takes exact words or numbers — matched ignoring case."""
    assert S.literal_items(" 12 Mio. € , bechtle ag\nBlue   Yonder;x") == ["12 Mio. €", "bechtle ag", "Blue Yonder"]
    r = S.Redactor(S.Choice(other="bechtle ag, 30k"), startup="Swiftron").learn(DECK)
    sent = r.mask(DECK)
    assert "Bechtle AG" not in sent and "30k" not in sent and "[HIDDEN_" in sent
    assert "Blue Yonder" in sent, "only what was typed goes"
    assert "Bechtle AG" in r.unmask(sent)


def test_what_the_company_gpt_receives_is_masked(monkeypatch):
    monkeypatch.setattr(cloud, "_cfg", {"enabled": True, "url": "https://cloud.invalid/v1", "key": "k", "auth": "bearer",
                                        "model": "m", "timeout": 5, "tasks": {"onepager_draft"}})
    monkeypatch.setattr(cloud, "_log", lambda *a, **k: None)
    sent = []

    def fake(body):
        sent.append(body)
        return {"choices": [{"message": {"content": json.dumps({"claim": "ROI [FIGURE_1] mit [COMPANY_1]"})},
                             "finish_reason": "stop"}], "usage": {}}
    monkeypatch.setattr(cloud, "_post", fake)
    r = S.Redactor(S.Choice(people=True, figures=True, companies=True), startup="Swiftron")
    cloud.use_redactor(r.learn(DECK, find_names=names))
    out = cloud.chat_json("system", DECK, {"type": "object"}, 100)
    body = json.dumps(sent[0], ensure_ascii=False)
    assert "Pit Ogermann" not in body and "Bechtle AG" not in body and "30k" not in body
    assert "placeholders" in sent[0]["messages"][0]["content"], "the model is told to keep them"
    assert out == {"claim": f"ROI {r.mapping['[FIGURE_1]']} mit {r.mapping['[COMPANY_1]']}"}
    cloud.off_for_this_run("nobody answered")
    assert not cloud.on("onepager_draft") and cloud.chat_json("s", "u", {}, 10) is None


def test_deck_pictures_with_text_figures_or_people_are_kept_back(monkeypatch, tmp_path):
    files = ["slide01_page.jpg", "slide02_img1.jpg", "slide03_img1.jpg", "slide04_img1.jpg", "slide05_img1.jpg"] \
        + [f"slide09_img{i}.jpg" for i in range(1, 8)]
    rows = {"slide02_img1.jpg": {"ok": True, "words": 0, "digits": 0, "faces": 0, "people": 0},
            "slide03_img1.jpg": {"ok": True, "words": 4, "digits": 0, "faces": 0, "people": 0},
            "slide04_img1.jpg": {"ok": True, "words": 0, "digits": 0, "faces": 2, "people": 1},
            "slide05_img1.jpg": {"ok": True, "words": 9, "digits": 12, "faces": 0, "people": 0}}

    class Done:
        stdout = "\n".join(json.dumps({"file": f, **r}) for f, r in rows.items())
    monkeypatch.setattr(S, "_checker", lambda: Path("/bin/true"))
    monkeypatch.setattr(S.subprocess, "run", lambda *a, **k: Done())
    allowed, held = S.screen_deck_images(tmp_path, files)
    why = dict(held)
    assert allowed == ["slide02_img1.jpg"]
    assert why["slide01_page.jpg"] == "a whole slide" and why["slide09_img3.jpg"] == "from a logo wall"
    assert why["slide03_img1.jpg"] == "has text" and why["slide04_img1.jpg"] == "shows people"
    assert why["slide05_img1.jpg"] == "shows figures"
    monkeypatch.setattr(S, "_checker", lambda: None)
    assert S.screen_deck_images(tmp_path, files)[0] == [], "no checker on this Mac: no deck picture is shown"


def test_the_server_checks_the_answer():
    from fastapi import HTTPException
    from api.routes.onepager import _sensitive_flag
    assert _sensitive_flag(None) == [] and _sensitive_flag("none") == ["--sensitive", "none"]
    flag = _sensitive_flag(json.dumps({"figures": True, "other": "  the   valuation ", "extra": "x"}))
    assert json.loads(flag[1]) == {"people": False, "figures": True, "companies": False, "other": "the valuation"}
    for bad in ("{oops", "[1]", json.dumps({"people": False})):
        with pytest.raises(HTTPException):
            _sensitive_flag(bad)


def test_only_marked_content_is_masked_never_our_instructions(monkeypatch):
    """9 Dec 2026: "60-90 Wörter, 3-5 Sätze" in the drafting prompt became
    "[FIGURE_37]-50 Wörter" because the deck had the same numbers. Only what
    llm.py marks as content is masked; an unmarked message is masked whole."""
    r = S.Redactor(S.Choice(figures=True), startup="Swiftron").learn("Wir haben 3 Piloten und 90 Kunden.")
    cloud.use_redactor(r)
    msg = "Schreibe 60-90 Wörter, 3-5 Sätze.\n" + cloud.content("Wir haben 3 Piloten und 90 Kunden.")
    out = cloud._mask_message(msg)
    assert out.startswith("Schreibe 60-90 Wörter, 3-5 Sätze.")
    assert "3 Piloten" not in out and "90 Kunden" not in out and "" not in out
    assert "90" not in cloud._mask_message("unmarked: 90 Kunden"), "no marks: everything is masked"


def test_off_the_mac_the_portable_engine_reads_the_pictures(monkeypatch, tmp_path):
    """G4: Tesseract + OpenCV where Apple Vision isn't available; without
    either, no deck picture is shown."""
    files = ["slide02_img1.jpg", "slide03_img1.jpg", "slide04_img1.jpg"]
    monkeypatch.setattr(S, "_checker", lambda: None)
    readings = {"slide02_img1.jpg": (0, 0, 0), "slide03_img1.jpg": (3, 0, 0), "slide04_img1.jpg": (0, 0, 2)}
    monkeypatch.setattr(S, "_portable_engine", lambda: (lambda p: readings[p.name][:2], lambda p: readings[p.name][2]))
    allowed, held = S.screen_deck_images(tmp_path, files)
    assert allowed == ["slide02_img1.jpg"]
    assert dict(held) == {"slide03_img1.jpg": "has text", "slide04_img1.jpg": "shows people"}
    monkeypatch.setattr(S, "_portable_engine", lambda: None)
    allowed, held = S.screen_deck_images(tmp_path, files)
    assert allowed == [] and all(r == "pictures could not be checked on this server" for _, r in held)
