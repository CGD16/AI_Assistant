"""Recognising web applications by what people say and by the titles of their pages."""

import pytest

from cgd.domain.web_apps import KNOWN, named
from cgd.policy.web import refusal


@pytest.mark.parametrize(
    ("said", "name"),
    [
        ("notion", "Notion"), ("Notions", "Notion"), ("die Notion-App", "Notion"),
        ("Google Calendar", "Google Kalender"), ("Spotify Web App", "Spotify"),
        ("WhatsApp", "WhatsApp"), ("Gmail im Browser", "Gmail"), ("Twitter", "X"),
    ],
)  # fmt: skip
def test_names_are_found(said: str, name: str):
    assert (found := named(said)) and found.name == name


@pytest.mark.parametrize(
    "said",
    ["", "Kalender", "Nation", "Skylab", "Software", "Store", "Browser", "KeePassXC", "PayPal",
     "Bitwarden", "Google", "Rechner", "Mail"],
)  # fmt: skip
def test_other_names_are_not(said: str):
    assert named(said) is None


def test_the_list_is_sound():
    names = [name for app in KNOWN for name in app.names]
    assert len(names) == len(set(names)), "each name means one application"
    for app in KNOWN:
        assert refusal(app.url) is None and "?" not in app.url


@pytest.mark.parametrize(
    ("title", "is_open"),
    [
        ("Notion", True), ("(2) Notion", True), ("Aufgaben | Notion", True),
        ("notion - Google Suche", False), ("Notion vs. Obsidian - Ein Blog", False),
        ("Wetter", False), ("", False),
    ],
)  # fmt: skip
def test_only_its_own_tab_counts_as_open(title: str, is_open: bool):
    service = named("Notion")
    assert service and service.is_in(title) is is_open


@pytest.mark.parametrize(
    ("title", "page"),
    [
        ("Der Arbeitsbereich mit Notion", "shown"), ("Log in | Notion", "login"),
        ("Fehler: Netzwerk-Zeitüberschreitung", "broken"), ("www.notion.so/login", "other"),
        ("Neuer Tab", "other"), ("", "other"),
    ],
)  # fmt: skip
def test_what_a_page_shows(title: str, page: str):
    service = named("Notion")
    assert service and service.page(title) == page
