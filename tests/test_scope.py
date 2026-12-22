"""Scope (owner decision, 7 Oct 2026): DACH first, then the EU; hubs and
associations are not startups; investors are left alone."""
import pytest

from processing import scope


@pytest.mark.parametrize("country,city,expected", [
    ("Germany", None, "dach"), ("Deutschland", None, "dach"), ("GERMANY", None, "dach"),
    ("Switzerland", None, "dach"), ("Austria, Germany", None, "dach"),
    ("France", None, "eu"), ("Sweden/Finland", None, "eu"), ("NETHERLANDS", None, "eu"),
    ("UK", None, "outside"), ("United Kingdom", None, "outside"), ("🇬🇧", None, "outside"),
    ("Norway", None, "outside"), ("Iceland", None, "outside"), ("UK and North Macedonia", None, "outside"),
    ("USA", None, "outside"), ("Europe", None, "unknown"), (None, None, "unknown"),
    (None, "London", "outside"), (None, "Munich", "unknown"),
])
def test_region(country, city, expected):
    assert scope.region(country, city) == expected


@pytest.mark.parametrize("name", [
    "Aktivsenioren Bayern e.V.", "Existenzgründungzentrum Memmingen und Unterallgäu",
    "Innova Allgäu Hightechpark Kaufbeuren", "UnternehmerTUM Accelerator", "Falling Walls Foundation",
    "Münchner Technologiezentrum (MTZ)", "Agentur Für Arbeit", "Campus Founders gGmbH",
    "Center for Digital Technology and Management (CDTM)", "Social Startup Hub Bayern",
])
def test_hubs_and_associations_are_caught(name):
    assert scope.hub_or_association(name)


@pytest.mark.parametrize("name", [
    "socialbee gGmbH",                 # a social startup: gGmbH alone is not a hub
    "Hubify", "Campus AI", "Bliro", "Atira",
    "Allianz Capital Partners", "Vito Ventures",     # investors: the owner's separate plan
])
def test_startups_and_investors_are_left_alone(name):
    assert scope.hub_or_association(name) is None


@pytest.mark.parametrize("country,city,ok", [
    ("Germany", None, True), ("Switzerland, USA", None, True), (None, None, True), (None, "Munich", True),
    ("Europe", None, True), ("Sweden", "K\u00f6ln", True),        # the two contradict: a person decides
    ("France", None, False), ("Spain", "Madrid", False), ("Finnland", "Oulu", False),
    ("Gro\u00dfbritannien", None, False), ("USA", None, False), (None, "London", False),
])
def test_only_dach_is_ingested(country, city, ok):
    assert scope.in_scope(country, city) is ok


def test_priority_points():
    assert scope.priority_points("Germany") == 2
    assert scope.priority_points("Spain") == 1
    assert scope.priority_points(None) == 0


def test_ingestion_skips_out_of_scope_and_hubs(make, db):
    from database.models import Startup
    rid, status = make("Scope Londonco", country="United Kingdom", description="CRM")
    assert (rid, status) == (None, None)
    rid, status = make("Scope Parisco", country="France", city="Paris", description="CRM")
    assert (rid, status) == (None, None)
    rid, status = make("Scope Gründerzentrum Testhausen", country="Germany")
    assert (rid, status) == (None, None)
    rid, status = make("Scope Munichco", country="Germany", city="Munich", description="widgets")
    assert rid and status == "new_master"
    assert db.query(Startup).filter(Startup.name.like("PYTEST Scope%")).count() == 1


@pytest.mark.parametrize("stored,names", [
    ("Deutschland", ["Germany"]), ("GERMANY", ["Germany"]), ("\u00d6sterreich", ["Austria"]),
    ("Germany, USA", ["Germany", "United States"]), ("Sweden/Finland", ["Sweden", "Finland"]),
    ("\U0001f1eb\U0001f1f7", ["France"]), ("Gro\u00dfbritannien", ["United Kingdom"]), ("Europe", ["Europe"]),
    (None, []), ("  ", []),
])
def test_each_country_has_one_name(stored, names):
    assert scope.countries(stored) == names


def test_the_browse_country_filter():
    assert scope.in_place("Switzerland, USA", "dach") and not scope.in_place("France", "dach")
    assert scope.in_place("Deutschland", "Germany") and not scope.in_place("Germany", "Austria")
    assert scope.in_place(None, "none") and not scope.in_place("Germany", "none") and not scope.in_place(None, "dach")
