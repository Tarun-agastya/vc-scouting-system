"""
F5 (plans/ONE_PAGER_FACT_INTEGRITY_PLAN.md): a third-party page counts only if,
besides the name, it carries one of the company's identity anchors.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "templates" / "one_pager"))

import facts as F       # noqa: E402
import identity         # noqa: E402

ATIRA_SITE = ("Atira orchestrates industrial sales. Atira extracts requirements from RFQ documents, "
              "configures complex products and generates quotes. Industrial sales teams use Atira "
              "to answer RFQ documents faster. Impressum: Atira GmbH, 82166 Gräfelfing.")
A = identity.build("Atira", "https://atira.ai/", [ATIRA_SITE], ["Munich"],
                   ["https://atira.ai/legal/impressum"])


def test_a_postcode_only_counts_as_a_city_on_the_impressum():
    """Retavi (8 Oct 2026): '1000 Funktionsweise' on a product page became a city anchor."""
    page = "Bis zu 1000 Funktionsweise Geräte integrieren. Hardware Automatisierung Hardware Automatisierung."
    a = identity.build("Retavi", "https://retavi.de/", [page], [], ["https://retavi.de/products/framework/"])
    assert "funktionsweise" not in a.cities
    assert "ihrer" not in identity.distinctive_words(["ihrer ihrer direkt direkt"], "X")


def test_anchors_come_from_the_companys_own_words():
    assert A.domain == "atira.ai"
    assert {"gräfelfing", "münchen", "munich"} <= A.cities
    assert {"industr", "documen"} <= A.words


def test_a_namesake_is_rejected():
    ok, why = identity.check("Atira Hotels — luxury rooms and spa in Bali. Book now.", "https://x.com/atira", A)
    assert not ok and "another company" in why


def test_the_real_company_is_kept_by_city_domain_or_its_own_words():
    assert identity.check("Munich-based startup Atira raises $17.5M", "https://tech.eu/a", A)[0]
    assert identity.check("See atira.ai for details on Atira", "https://n.com/a", A)[0]
    assert identity.check("Atira helps industrial teams with RFQ documents", "https://n.com/b", A)[0]


def test_one_shared_word_is_not_enough():
    assert not identity.check("Atira industrial design studio", "https://n.com/c", A)[0]


def test_job_boards_never_count_as_evidence():
    jb = F.Candidate("team_size", "1000+", "1,000+", F.classify_url("https://apps.mylearning.org/jobs/x"),
                     "https://apps.mylearning.org/jobs/x", "", None, 1000, None)
    li = F.Candidate("team_size", "16", "16", "linkedin", "https://linkedin.com/company/atira", "", None, 16, 16)
    assert jb.kind == "jobboard"
    d = F.decide("team_size", [jb, li])
    assert (d.value, d.conflict) == ("16", False)


def test_agent_based_is_not_a_city():
    c = F.extract_candidates([F.Source("own_site", "https://bliro.io", "Agent-based workflows for sales")])
    assert c["location"] == []


# ── F6: settle / confirm facts; the export gate ───────────────────────────────

def _conflicted():
    return {"lang": "de", "claim": "X", "name": "Bliro", "location": "München", "founded": "2022",
            "team_size": "ca. 28",
            "facts": {"team_size": {"value": "ca. 28", "reason": "outranks", "conflict": True,
                                    "alternatives": [{"value": "6", "kind": "aggregator", "url": "https://p"}]}},
            "sections": {k: "Text mit 1 Zahl." for k in ("loesung", "mehrwerte", "usp", "zielgruppe", "geschaeftsmodell", "prestige")},
            "visuals": {"visual_solution": {"placeholder": "x"}, "visual_how_it_works": {"placeholder": "x"}},
            "review": {"status": "draft", "open_questions": ["Team size: sources disagree — …", "Other"]}}


def test_export_is_blocked_while_a_conflict_is_unchecked():
    import render
    assert any("sources disagreed on team_size" in p for p in render.validate(_conflicted(), Path("x.yaml")))


def test_confirming_unblocks_export():
    import render, setfact
    assert render.validate(setfact.confirm(_conflicted()), Path("x.yaml")) == []


def test_setting_a_fact_makes_it_your_input_and_clears_its_question():
    import render, setfact
    d = setfact.set_fact(_conflicted(), "team_size", "31")
    assert d["team_size"] == "31" and d["manual"]["team_size"] == "31"
    assert d["facts"]["team_size"]["conflict"] is False and d["facts"]["team_size"]["reason"] == "manual"
    assert d["review"]["open_questions"] == ["Other"]
    assert render.validate(d, Path("x.yaml")) == []


def test_setfact_updates_both_language_files(tmp_path):
    import subprocess, yaml
    for lang in ("de", "en"):
        (tmp_path / f"bliro.{lang}.yaml").write_text("# header\n" + yaml.safe_dump({**_conflicted(), "lang": lang}),
                                                     encoding="utf-8")
    tool = Path(__file__).resolve().parent.parent / "templates" / "one_pager" / "setfact.py"
    r = subprocess.run([sys.executable, str(tool), str(tmp_path / "bliro"), "--field", "team_size", "--value", "ca. 30"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    for lang in ("de", "en"):
        text = (tmp_path / f"bliro.{lang}.yaml").read_text(encoding="utf-8")
        assert text.startswith("# header") and yaml.safe_load(text)["team_size"] == "ca. 30"


# ── F7: the audit ─────────────────────────────────────────────────────────────

def test_audit_classes(tmp_path):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "templates" / "one_pager" / "tools"))
    import fact_audit as fa
    assert fa.classify("team_size", "6", "30–31") == "WRONG"
    assert fa.classify("team_size", "ca. 28", "30–31") == "close"
    assert fa.classify("team_size", "31", "30–31") == "correct"
    assert fa.classify("team_size", "k. A.", "30–31") == "withheld"
    assert fa.classify("location", "Munich", "München") == "correct"
    assert fa.classify("founded", "2023 (GmbH)", "2023") == "correct"


def test_audit_redecides_from_stored_candidates(tmp_path):
    import yaml
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "templates" / "one_pager" / "tools"))
    import fact_audit as fa
    (tmp_path / "bliro.de.yaml").write_text(yaml.safe_dump({
        "team_size": "6",
        "fact_candidates": {"team_size": [
            {"value": "6", "kind": "aggregator", "url": "https://pitchbook.com/p", "low": 6, "high": 6},
            {"value": "28", "kind": "linkedin", "url": "https://linkedin.com/company/bliro-io", "low": 28, "high": 28},
            {"value": "1–10", "kind": "database", "url": "hubdrive://x", "low": 1, "high": 10}]}}), encoding="utf-8")
    truth = {"bliro": {"team_size": {"value": "30–31"}}}
    assert fa.audit(tmp_path, truth)[0][4] == "WRONG"                       # what shipped
    assert fa.audit(tmp_path, truth, re_decide=True)[0][2:] == ("ca. 28", "30–31", "close")


def test_spelling_variants_from_the_source_text():
    """UnternehmerTUM's tile: heading 'aquiAIo', text 'aquAIo' (the real name)."""
    import research

    text = "aquiAIo:\naquiAIo aquAIo offers smart maintenance as a service to water utilities."
    assert research.spelling_variants("aquiAIo", text) == ["aquAIo"]
    assert research.spelling_variants("Acme Robotics", "Acme Robotix builds arms") == [], "one-word names only"
    assert research.spelling_variants("Qodia", "Qodia, Quora and Codia") == [], "short names give false variants"
