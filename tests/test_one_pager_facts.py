"""
facts.py (Phase F1, plans/ONE_PAGER_FACT_INTEGRITY_PLAN.md): every candidate
value for team size / founding year / location / funding, with its source.
The cases are the real ones found on 6-7 Oct 2026.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "templates" / "one_pager"))

import facts as F  # noqa: E402

S = F.Source

BLIRO = [
    S("aggregator", "https://pitchbook.com/profiles/company/510213-34",
      "Headquartered in Munich, Germany. ### What is the size of bliro? bliro has 6 total employees. "
      "## Year Founded 2022 Year Founded ## Employees 6 Employees ## Latest Deal Amount $2.91M"),
    S("linkedin", "https://www.linkedin.com/company/bliro-io",
      "## Employees - Now: 28 ## Leadership - Maurice Schweitzer, Co-Founder and CEO"),
    S("database", "hubdrive://startup/x", "Name: Bliro\nEmployees: 1-10"),
]


def _vals(cands, field):
    return [(c.value, c.kind) for c in cands[field]]


def test_bliro_every_team_size_with_its_source():
    c = F.extract_candidates(BLIRO, "Bliro")
    assert ("6", "aggregator") in _vals(c, "team_size")
    assert ("28", "linkedin") in _vals(c, "team_size")
    assert ("1–10", "database") in _vals(c, "team_size")
    six = next(x for x in c["team_size"] if x.value == "6")
    assert "pitchbook.com" in six.url and "employees" in six.snippet.lower()


def test_bliro_disagreement_is_reported():
    """6 and 1–10 overlap; 28 does not — exactly the conflict nobody saw."""
    split = F.disagreements(F.extract_candidates(BLIRO, "Bliro"))
    assert "team_size" in split and "28" in split["team_size"]


def test_ranges_that_overlap_are_not_a_disagreement():
    c = F.extract_candidates([S("linkedin", "https://linkedin.com/company/x", "Employees: 11-50"),
                              S("own_site", "https://x.de", "Unser Team: 28 Mitarbeitende")], "X")
    assert "team_size" not in F.disagreements(c)


def test_numbers_that_are_not_headcounts_are_ignored():
    c = F.extract_candidates([S("own_site", "https://b.io",
                                "Spart 6 bis 8 Stunden pro Woche. Über 2,000 Kunden. 22 % höhere Conversion. "
                                "Seit 2022 im Einsatz.")], "B")
    assert c["team_size"] == []


def test_listing_neighbours_headcounts_do_not_count():
    """REEcover's axomap snippet: the headcounts across '...' were other startups'."""
    t = ("REEcover logo. REEcover is an ... 11-50 employees (LinkedIn; ~21 employees visible) ... "
         "Team size observed: 2-10 employees. REEcover Website: reecover.ch")
    c = F.extract_candidates([S("news", "https://axomap.com/maps/x", t)], "REEcover")
    assert [x.value for x in c["team_size"]] == ["2–10"]


def test_a_news_fact_far_from_the_name_does_not_count():
    t = "REEcover won the award. " + "x " * 200 + "OtherCo has 40 employees."
    c = F.extract_candidates([S("news", "https://n.ch/a", t)], "REEcover")
    assert c["team_size"] == []


def test_founding_year_in_its_many_phrasings():
    c = F.extract_candidates([S("news", "https://n", "REEcover, a 2023 ETH Zurich spin-off."),
                              S("own_site", "https://b.io", "Bliro wurde 2022 gegründet."),
                              S("aggregator", "https://p", "Year Founded 2022")], "REEcover")
    assert {x.value for x in c["founded"]} == {"2023", "2022"}


def test_location_from_the_imprint_and_phrases_not_job_titles():
    c = F.extract_candidates([
        S("own_imprint", "https://bliro.io/de/imprint", "Bliro GmbH, Leopoldstraße 31, 80802 München Geschäftsführer: X"),
        S("news", "https://n", "The Munich-based startup. Sitz in Frankfurt am Main."),
        S("registry", "https://northdata.de/x", "Musterweg 1, 83646 Bad Tölz"),
        S("news", "https://m", "Headquarters: United States"),
    ])
    vals = {x.value for x in c["location"]}
    assert vals == {"München", "Munich", "Frankfurt am Main", "Bad Tölz"}


def test_postcodes_are_only_trusted_on_address_pages():
    c = F.extract_candidates([S("news", "https://n", "Call 80802 München or see page 12345 Berlin")])
    assert c["location"] == []


def test_the_same_city_in_two_languages_is_no_disagreement():
    c = F.extract_candidates([S("own_imprint", "https://x/impressum", "80331 München"),
                              S("linkedin", "https://linkedin.com/company/x", "Headquarters: Munich")])
    assert "location" not in F.disagreements(c)


def test_funding_needs_a_currency():
    c = F.extract_candidates([S("news", "https://t", "Atira raises $17.5M. It has 3 million users. "
                                                  "Die Firma erhielt 1,2 Mio. Euro.")], "Atira")
    assert {x.value for x in c["funding_total"]} == {"USD 17.5M", "EUR 1.2M"}


def test_source_kinds():
    assert F.classify_url("https://www.bliro.io/de/imprint", "bliro.io") == "own_imprint"
    assert F.classify_url("https://www.bliro.io/de", "bliro.io") == "own_site"
    assert F.classify_url("https://de.linkedin.com/company/x") == "linkedin"
    assert F.classify_url("https://pitchbook.com/profiles/company/1") == "aggregator"
    assert F.classify_url("https://www.northdata.de/X") == "registry"
    assert F.classify_url("https://tech.eu/2026/x") == "news"


def test_your_input_is_a_source_of_its_own_kind():
    c = F.extract_candidates(F.manual_sources({"team_size": "ca. 30", "location": "München"}))
    assert ("30", "manual") in _vals(c, "team_size") and ("München", "manual") in _vals(c, "location")


# ── F2: decide by rule ────────────────────────────────────────────────────────

def test_bliro_prints_linkedin_not_pitchbook():
    d = F.decide("team_size", F.extract_candidates(BLIRO, "Bliro")["team_size"])
    assert (d.value, d.reason, d.approximate, d.chosen.kind) == ("28", "outranks", True, "linkedin")
    assert {a.value for a in d.alternatives} == {"6", "1–10"}


def test_equal_ranked_sources_that_disagree_print_nothing():
    c = F.extract_candidates([S("news", "https://a", "Atira has 1,000+ employees"),
                              S("aggregator", "https://p", "Atira Employees 22")], "Atira")
    d = F.decide("team_size", c["team_size"])
    assert d.value is None and d.reason == "conflict" and d.conflict


def test_the_database_alone_cannot_set_team_size():
    d = F.decide("team_size", F.extract_candidates([S("database", "hubdrive://x", "Employees: 1-10")])["team_size"])
    assert d.value is None and d.reason == "weak"


def test_your_input_beats_everything():
    c = F.extract_candidates(F.manual_sources({"team_size": "31"}) + BLIRO, "Bliro")
    d = F.decide("team_size", c["team_size"])
    assert (d.value, d.reason, d.conflict) == ("31", "manual", False)


def test_the_imprint_outranks_news_for_location():
    c = F.extract_candidates([S("own_imprint", "https://atira.ai/legal/impressum", "82166 Gräfelfing"),
                              S("news", "https://t", "Munich-based startup Atira")], "Atira")
    d = F.decide("location", c["location"])
    assert (d.value, d.reason) == ("Gräfelfing", "outranks")


def test_agreeing_sources_are_not_a_conflict():
    c = F.extract_candidates([S("own_imprint", "https://x/impressum", "80331 München"),
                              S("linkedin", "https://linkedin.com/company/x", "Headquarters: Munich")])
    d = F.decide("location", c["location"])
    assert d.reason == "agreed" and not d.conflict


def test_dated_news_outranks_an_old_aggregator_only_when_recent():
    from datetime import date
    fresh = F.Candidate("team_size", "40", "40 employees", "news", "https://n", "", date.today().isoformat(), 40, 40)
    stale = F.Candidate("team_size", "40", "40 employees", "news", "https://n", "", "2019-01-01", 40, 40)
    agg = F.Candidate("team_size", "8", "8 employees", "aggregator", "https://p", "", None, 8, 8)
    assert F.decide("team_size", [fresh, agg]).value == "40"
    assert F.decide("team_size", [stale, agg]).value is None


def test_the_model_lends_wording_but_cannot_decide():
    deck = [S("deck", "deck:x.pdf", "Gegruendet 2021 in Isny.")]
    model = F.model_candidates({"location": "Isny", "founded": "2021 (GmbH)", "team_size": "9"}, deck)
    c = F.extract_candidates(deck)
    for m in model:
        c.setdefault(m.field, []).append(m)
    assert F.decide("location", c["location"]).value == "Isny"        # confirmed in the deck's own words
    assert F.decide("founded", c["founded"]).value == "2021 (GmbH)"   # the deck's year, the model's wording
    assert F.decide("team_size", c["team_size"]).value is None        # only the model says 9


# ── F3: figures in the prose, in context ──────────────────────────────────────

SITE = [S("own_site", "https://bliro.io", "Bliro saves sales reps 6-8 hours per week. "
                                          "22% higher conversion rates and 11 % larger deals."),
        S("aggregator", "https://pitchbook.com/p", "bliro has 6 total employees"),
        S("news", "https://tech.eu/a", "Atira raises $17.5M")]


def _problems(text, sources=SITE):
    return [(i.number, i.problem) for i in F.check_figures(text, sources)]


def test_a_figure_with_the_same_unit_in_another_language_passes():
    assert _problems("Die Plattform spart 6 bis 8 Stunden pro Woche.") == []
    assert _problems("Die Conversion-Rate steigt um 22 %.") == []


def test_a_number_that_exists_only_about_something_else_is_caught():
    """The Bliro trap: '6' exists (hours, and PitchBook's headcount)."""
    assert _problems("Bliro hat 6 Mitarbeiter.") == [("6", "third_party")]


def test_a_wrong_unit_is_caught():
    assert _problems("Der Deal-Wert steigt um 11 Tonnen.") == [("11", "unit")]


def test_a_number_in_no_source_is_caught():
    assert _problems("Die Kosten sinken um 37 %.") == [("37", "missing")]


def test_money_written_differently_still_matches():
    assert _problems("Atira sammelte 17,5 Mio. USD ein.") == [("17,5", "third_party")]


def test_chemical_formulas_are_not_figures():
    assert _problems("Reduziert CO2 deutlich.") == []


def test_a_year_is_never_cut_into_a_headcount():
    """REVAMP's deck: 'FTE 2030 ≈ 60' (planned staff in 2030) became 'Team: 203'."""
    c = F.extract_candidates([S("deck", "deck:x.pdf", "Break-even 2029 SaaS-Quote 2030 53 % FTE 2030 ≈ 60 REVAMP CDI GmbH")])
    assert [x.value for x in c["team_size"]] == []
    c = F.extract_candidates([S("linkedin", "https://linkedin.com/company/x", "Employees: 1,000+ and Employees 28")])
    assert {x.value for x in c["team_size"]} == {"1000+", "28"}


def test_a_year_and_the_next_line_are_not_an_address():
    """Resonyx: your input 'Founded 2024 / Headquarters: Oslo(Norway)' offered
    'Headquarters' as an alternative location."""
    c = F.extract_candidates(F.manual_sources({"founded": "2024", "location": "Oslo(Norway)"}))
    assert [x.value for x in c["location"]] == ["Oslo"]
    c = F.extract_candidates([S("own_imprint", "https://x.de/impressum", "Musterweg 1\n80331 München")])
    assert [x.value for x in c["location"]] == ["München"]


def test_a_figure_written_out_from_k_or_mio_is_found():
    """Swiftron, 9 Dec 2026: the deck says "11,6x ROI bei 30k € ACV", the draft
    writes "30.000 €" — the same figure, flagged as "in no source". A figure
    nobody stated is still flagged."""
    src = [F.Source("deck", "deck:x", "W I N ? 11,6x ROI bei 30k € ACV. Ein KMU verliert "
                                          "durchschnittlich 1,7 Mio. € p.a. durch Datenblindheit.")]
    assert F.check_figures("Ein ROI von 11,6× bei einem ACV von 30.000 €.", src) == []
    assert F.check_figures("Verluste von 1.700.000 € pro Jahr.", src) == []
    assert [i.problem for i in F.check_figures("Ein ACV von 45.000 €.", src)] == ["missing"]
