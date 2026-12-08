"""
People's names are swapped for placeholders before text goes to the cloud
model, and back afterwards (reasoning/pseudonymize.py, owner 8 Dec 2026).
No database needed: the stored-name list is stubbed.
"""
import pytest

from reasoning import pseudonymize as p


@pytest.fixture(autouse=True)
def _no_db(monkeypatch):
    monkeypatch.setattr(p, "_stored_names", lambda: ("Garry Lazovskis", "Minh Vu Ngo"))


def test_title_role_and_stored_names_are_masked():
    text = ("Dr. Vivien Karl leads the lab. Gründerin Anna Berg und Max Kühn bauen Beton. "
            "Jan Ott (CEO) said so. Investors: Garry Lazovskis and minh vu ngo.")
    masked, mapping = p.mask(text)
    for name in ("Vivien Karl", "Anna Berg", "Max Kühn", "Jan Ott", "Garry Lazovskis", "vu ngo"):
        assert name.lower() not in masked.lower(), name
    assert "Beton" in masked and "[PERSON_" in masked
    assert len(set(mapping.values())) == len(mapping)


def test_same_name_same_placeholder_across_texts():
    m1, mapping = p.mask("Founder Anna Berg started it.")
    m2, mapping = p.mask("Later Anna Berg raised money.", mapping=mapping)
    ph = next(k for k, v in mapping.items() if v == "Anna Berg")
    assert ph in m1 and ph in m2


def test_known_names_are_masked_even_without_a_cue():
    masked, mapping = p.mask("Lena Vogt built the sensor.", known=["Lena Vogt"])
    assert "Lena Vogt" not in masked and mapping


def test_the_startup_itself_is_kept():
    masked, _ = p.mask("Astra Labs (CEO Jan Ott) builds robots.", keep=["Astra Labs"])
    assert "Astra Labs" in masked and "Jan Ott" not in masked


def test_lone_surnames_and_companies_stay():
    masked, mapping = p.mask("Müller liefert Beton an die Berg AG in München.")
    assert masked == "Müller liefert Beton an die Berg AG in München." and mapping == {}


def test_unmask_puts_names_back_even_without_brackets():
    mapping = {"[PERSON_1]": "Anna Berg", "[PERSON_2]": "Max Kühn"}
    out = p.unmask({"founders": ["[PERSON_1]", "PERSON_2"], "note": "by [PERSON_1]", "n": 3}, mapping)
    assert out == {"founders": ["Anna Berg", "Max Kühn"], "note": "by Anna Berg", "n": 3}


def test_a_known_person_inside_the_startup_name_is_still_masked():
    masked, _ = p.mask("Vera Meinert gründete ein Proptech.", keep=["Vera Meinert's Proptech-Startup"],
                       known=["Vera Meinert"])
    assert "Vera Meinert" not in masked


def test_names_in_web_addresses_are_masked():
    masked, _ = p.mask("Mehr: https://example.de/team/garry-lazovskis und Garry Lazovskis.")
    assert "lazovskis" not in masked.lower()


def test_other_spellings_of_a_name_are_masked():
    masked, _ = p.mask("Said António Castro. See /team/evelyn-grossmann and Max Kuehn.",
                       known=["Antonio Castro", "Evelyn Großmann", "Max Kühn"])
    for part in ("Castro", "grossmann", "Kuehn"):
        assert part.lower() not in masked.lower(), part


def test_founders_are_read_from_raw_data_in_every_stored_shape():
    assert p.founder_names_in(["Anna Berg", {"name": "Max Kühn"}, "", None]) == ["Anna Berg", "Max Kühn"]
    assert p.founder_names_in("['Richard Eckl']") == ["Richard Eckl"]
    assert p.founder_names_in("Anna Berg, Max Kühn und Lena Vogt") == ["Anna Berg", "Max Kühn", "Lena Vogt"]
