from datetime import date

import pytest

from cgd.domain.evidence import Evidence, calendar_days, contradictions, readings, unsupported

TODAY = date(2026, 12, 30)


@pytest.fixture
def evidence() -> Evidence:
    found = Evidence()
    found.add("Summe 1.234,56 EUR am 2026-05-03, 19 % MwSt, bis 5 PM\nJan 7; 250000 Stück")
    found.add("[3] Betrag 99,90 € (?) (200, 300)\n[4] Termin 14:30 (500, 777)")
    return found


@pytest.mark.parametrize(
    "said",
    [
        "1.234,56 €", "$1,234.56", "rund 1.235 €", "3. Mai 2026", "3. Mai", "03.05.26",
        "May 3, 2026", "19 %", "17:00 Uhr", "um 14:30", "14.30 Uhr", "7. Januar 2027",
        "0,25 Mio. €", "heute, 30.12.2026", "3 Tage", "Kapitel 3.4", "Python 3.13.2",
        "Tel. 0911 123456",
    ],
)  # fmt: skip
def test_what_was_read_may_be_written_in_another_way(evidence: Evidence, said: str):
    assert unsupported(said, evidence, TODAY) == ([], [])


@pytest.mark.parametrize(
    "said", ["1.300 €", "1200 €", "4. Mai", "15:30", "21 %", "3. Mai 2025", "13 Tage"]
)
def test_what_was_not_read_is_found(evidence: Evidence, said: str):
    assert unsupported(f"Es sind {said} geworden.", evidence, TODAY) == ([said], [])


def test_numbers_of_the_program_itself_are_no_evidence(evidence: Evidence):
    assert unsupported("777 €", evidence, TODAY) == (["777 €"], [])


def test_unsure_texts_are_kept_apart(evidence: Evidence):
    assert unsupported("99,90 €", evidence, TODAY) == ([], ["99,90 €"])


def test_numbers_are_read_in_both_languages():
    assert {str(n) for n in readings("1.234")} == {"1234", "1.234"}
    assert [str(n) for n in readings("1.234,50")] == ["1234.50"]


@pytest.mark.parametrize(
    "text",
    [
        "12,50 € + 7,50 € = 20,00 €", "3 + 5 * 2 = 13", "10 / 3 = 3,33", "1.000 x 3 = 3000",
        "1,000 * 3 = 3000", "9:40 + 2:30 = 12:10", "20 : 4 = 5", "(3 + 4) * 2 = 14",
        "2 ^ 3 + 1 = 9", "-3 + 5 = 2", "19 % von 100 = 19", "2 * 3 = 6 + 1", "1 / 0 = 0",
        "Montag, 4. Januar 2027", "Mittwoch, 30. Dezember",
    ],
)  # fmt: skip
def test_what_is_right_stays(text: str):
    assert contradictions(text, TODAY) == []


@pytest.mark.parametrize(
    ("text", "right"),
    [
        ("3 + 5 * 2 = 16", "13"),
        ("Zusammen: **12,50 € + 7,50 € = 21,00 €**", "20"),
        ("5 - 3 = 3", "2"),
        ("Dienstag, den 04.01.2027", "Montag"),
        ("Tuesday, January 4, 2027", "Montag"),
        ("Freitag, 31.02.2027", "gibt es nicht"),
    ],
)
def test_mistakes_are_computed(text: str, right: str):
    (found,) = contradictions(text, TODAY)
    assert right in found


def test_the_head_of_a_calendar_proves_a_date():
    today = date(2027, 1, 1)
    evidence = Evidence()
    evidence.sure |= calendar_days(
        "MO 28: 09:00 Team\nDI5: Zahnarzt\nDI 14:00\nFR 7: falsch", today
    )
    assert evidence.sure.days == {(28, 12, 2026), (5, 1, 2027)}
    assert unsupported("Am Dienstag, 5. Januar, ist der Zahnarzt.", evidence, today) == ([], [])
    assert unsupported("Am 6. Januar ist der Zahnarzt.", evidence, today)[0] == ["6. Januar"]
