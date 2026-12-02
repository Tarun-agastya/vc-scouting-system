"""
The dashboard in German (Dec 2026 — ui/static/js/i18n.js, i18n/de.js):

  - the German list is valid, and every {part} in a German entry is in its English
  - the translator turns UI text German and leaves stored text alone — an
    AI explanation once came out as "the city von Munich"
  - every page name in the menu has its German
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "ui" / "static"


def _german():
    text = (STATIC / "js" / "i18n" / "de.js").read_text()
    return json.loads(text[text.index("export default") + len("export default"): text.rindex("}") + 1])


def test_the_german_list_is_valid():
    de = _german()
    assert len(de) > 1000
    for en, german in de.items():
        assert german.strip(), en
        missing = set(re.findall(r"\{(\w+)\}", german)) - set(re.findall(r"\{(\w+)\}", en))
        assert not missing, f"{en!r}: German uses {missing}, which the English doesn't have"


def test_every_menu_page_has_german():
    de = _german()
    labels = re.findall(r'<span class="nav__label">([^<]+)</span>', (STATIC / "index.html").read_text())
    labels = [l.replace("&amp;", "&") for l in labels]
    assert len(labels) >= 13
    same = {"One-Pager", "Regionale Unternehmen"}       # already German
    assert [l for l in labels if l not in de and l not in same] == []


PROBE = """
globalThis.localStorage = { getItem: () => "de", setItem() {} };
Object.defineProperty(globalThis, "navigator", { value: { language: "de-DE" }, configurable: true });
globalThis.document = { documentElement: {} };
const { t } = await import(process.argv[2]);
const cases = JSON.parse(process.argv[3]);
console.log(JSON.stringify(cases.map((c) => t(c))));
"""

CASES = {
    # UI text becomes German
    "Overview": "Übersicht",
    "1–50 of 3,888": "1–50 von 3,888",
    "3,888 startups": "3,888 Startups",
    "Smoke is now an admin": "Smoke ist jetzt Admin",
    "Company ↑": "Firma ↑",
    "1. Dez., 01:43 · 40 judged · 0 closed for you": "1. Dez., 01:43 · 40 beurteilt · 0 für dich erledigt",
    "Couldn't load history (Request timed out — is the API running?)":
        "Verlauf konnte nicht geladen werden (Zeitüberschreitung – läuft die API?)",
    "Delete 3 one-pagers?\n\nA\n\nBoth language versions, the extracted images and any saved deck of each go "
    "to the Trash.": "3 One-Pager löschen?\n\nA\n\nBeide Sprachversionen, die extrahierten Bilder und ein "
                     "gespeichertes Deck kommen jeweils in den Papierkorb.",
    # Stored text stays exactly as it is
    "The name '#4 City Demo Day – Kreislaufwirtschaft' refers to a real event organized by the city of Munich, "
    "not a company.": None,
    "We build software for startups": None,
    "Munich Startup": None,
}


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_translator_changes_ui_text_and_leaves_stored_text_alone(tmp_path):
    probe = tmp_path / "probe.mjs"
    probe.write_text(PROBE)
    out = subprocess.run(["node", str(probe), str(STATIC / "js" / "i18n.js"), json.dumps(list(CASES))],
                         capture_output=True, text=True, timeout=30, check=True).stdout
    got = dict(zip(CASES, json.loads(out)))
    for en, want in CASES.items():
        assert got[en] == (en if want is None else want), en
