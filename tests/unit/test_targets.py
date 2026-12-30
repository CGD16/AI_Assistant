"""Whether a click goes where it is meant to go. The wrong ones have really happened."""

import pytest

from cgd.tools.screen import Item
from cgd.tools.targets import (
    contradiction,
    fits,
    is_mere_label,
    is_scrap,
    same_goal,
    says_saved,
)


@pytest.mark.parametrize(
    ("label", "target", "expected"),
    [
        ("Speichern", "Speichern", True),
        ("Speichem", "Speichern", True),
        ("DO 31", "31", True),
        ("The US Struck Cuba   20:45", "The US Struck Cuba", True),
        ("b", "Speichern", False),
        ("SA", "Speichern", False),
        ("MEZ", "Endzeit 12:00", False),
        ("Ai", "Mail", False),
        ("28", "31", False),
        ("2031", "31", False),
        ("2. Januar", "12. Januar", False),
        ("Montag, 3. November", "Montag, 30. November", False),
        ("Titel hinzuf&gen", "Titel hinzufügen", True),
        (">", ">", True),
        ("&", ">", False),
    ],
)
def test_a_text_fits_what_was_meant(label: str, target: str, expected: bool):
    assert fits(label, target) == expected


@pytest.mark.parametrize("label", ["b", "MEZ", "(GMT+01:00) MEZ", "SA", "w", "Q2 0 &", "UTC+1"])
def test_signs_and_scraps_are_only_labels(label: str):
    assert is_mere_label(label, "Endzeit ändern")


@pytest.mark.parametrize("label", ["28", "Speichern", "12:00", "DO 31", "OK", "31. Dez. 2026", ""])
def test_what_can_be_clicked_is_no_mere_label(label: str):
    assert not is_mere_label(label, "Endzeit ändern")


def test_a_cross_closes():
    assert is_mere_label("x", "Endzeit ändern") and not is_mere_label("x", "Dialog schließen")
    assert is_scrap(Item("w", 0, 0, 9, 9)) and not is_scrap(Item("7", 0, 0, 9, 9))


@pytest.mark.parametrize(
    ("label", "goal", "fails"),
    [
        ("1. Jan.", "Endzeit ändern", True),
        ("Montag, 30. November", "Startzeit setzen", True),
        ("12:00", "Endzeit ändern", False),
        ("30", "Datum auf 31. Dezember setzen", True),
        ("31", "Datum auf 31. Dezember setzen", False),
        ("Kaufland", "Termin speichern", True),
        ("Speichern", "Termin speichern", False),
        ("Erstellen", "Termin speichern", False),
        ("1. Jan.", "Datum ändern", False),
    ],
)
def test_what_a_step_cannot_need(label: str, goal: str, fails: bool):
    assert bool(contradiction(label, goal)) == fails


def test_goals_and_messages():
    assert same_goal("Endzeit ändern", "endzeit  ändern!")
    assert same_goal("Endzeit ändern", "Die Endzeit auf 12:00 Uhr setzen")
    assert not same_goal("Mail 1 öffnen", "Mail 2 öffnen")
    assert not same_goal("Termin Klein öffnen", "Termin Kaufland öffnen")
    assert not same_goal("Endzeit ändern", "Startzeit ändern")
    assert says_saved("Termin gespeichert") and says_saved("Event saved")
    assert not says_saved("Nicht gespeichert") and not says_saved("Speichern")
