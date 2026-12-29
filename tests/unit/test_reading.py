import time

import pytest

from cgd.speech.reading import segments, speakable


@pytest.mark.parametrize(
    ("written", "spoken"),
    [
        (
            "Am 28.12.2026 um 9:30 Uhr",
            "Am achtundzwanzigsten Dezember zweitausend sechsundzwanzig um 9 Uhr dreißig.",
        ),
        (
            "Bis zum 3.1. oder 2026-02-01",
            "Bis zum dritten Januar oder erster Februar zweitausend sechsundzwanzig.",
        ),
        ("Um 9.30 Uhr, 14:05, 10–12 Uhr", "Um 9 Uhr dreißig, 14 Uhr 5, 10 bis 12 Uhr."),
        ("Mo–Fr, am Sa. zu", "Montag bis Freitag, am Samstag zu."),
        (
            "95,57 € von 1.234,50 EUR",
            "fünfundneunzig Euro siebenundfünfzig von zwölfhundert vierunddreißig Euro fünfzig.",
        ),
        ("12,5 % bei -5 °C", "12 Komma 5 Prozent bei minus 5 Grad Celsius."),
        ("z. B. 3 GB, d.h. ca. 2x", "zum Beispiel 3 Gigabyte, das heißt circa 2 mal."),
        ("Obst usw. Danach 2 Mio. Euro", "Obst und so weiter. Danach 2 Millionen Euro."),
        (
            "1.000 €, 348 GB, 101",
            "eintausend Euro, dreihundert achtundvierzig Gigabyte, einhundert eins.",
        ),
        ("1998 waren es 1.000.000", "neunzehnhundert achtundneunzig waren es 1000000."),
        ("Der 7. Mai, vom 3. bis 20. Juni", "Der siebte Mai, vom dritten bis zwanzigsten Juni."),
        ("Im 3. Quartal. Es sind 12. Dann", "Im dritten Quartal. Es sind 12. Dann."),
        # These look similar, but are something else.
        ("Version 1.2.3, IP 192.168.100.200", "Version 1.2.3, IP 192.168.100.200."),
        ("Am 31.13. geht es nicht", "Am 31.13. geht es nicht."),
        ("Ein Hut, d. h. und/oder", "Ein Hut, das heißt und/oder."),
    ],
)
def test_numbers_and_abbreviations(written: str, spoken: str):
    assert speakable(written) == spoken


@pytest.mark.parametrize(
    ("markdown", "spoken"),
    [
        ("## Titel\n- **Eins**\n- `zwei_drei`!", "Titel. Eins. zwei drei!"),
        ("| Stadt | Grad |\n|---|---:|\n| Köln | 7 |", "Stadt, Grad. Köln, 7."),
        (
            "Siehe [Zeit](https://zeit.de/a_b) und https://www.dwd.de/x?y=1.",
            "Siehe Zeit und dwd.de",
        ),
        ("Liegt in ~/cgd-workspace/a.md und src/cgd/app.py", "Liegt in a.md und app.py."),
        ("Gern 😀👍🏽!", "Gern!"),
        ("---", ""),
        ("Kalt. Quellen: [DWD](https://dwd.de)", "Kalt."),
        ("**Quellen:** [A](https://a.de), [B](https://b.de)", ""),
        ("Kalt.\n\nQuellen:\n- [A](https://a.de)\n- https://b.de", "Kalt."),
    ],
)
def test_formatting_and_sources_are_not_read(markdown: str, spoken: str):
    assert speakable(markdown).startswith(spoken) and bool(speakable(markdown)) == bool(spoken)


@pytest.mark.parametrize("part", ["a/", "[", "1.", "- ", "https://", "[a](", "z. ", "_", "1.000."])
def test_strange_text_does_not_take_long(part: str):
    start = time.perf_counter()
    speakable(part * (2000 // len(part)))
    assert time.perf_counter() - start < 0.5


def test_an_english_sentence_keeps_its_numbers():
    assert speakable("The meeting starts at 10:30 with 25 people.") == (
        "The meeting starts at 10:30 with 25 people."
    )


def test_neighbouring_lines_in_one_language_stay_together():
    found = segments("- Guten Morgen\n- Es ist 9 Uhr\n\nThe weather is nice today.")
    assert [(part.language, part.text.strip()) for part in found] == [
        ("de", "Guten Morgen. Es ist 9 Uhr."),
        ("en", "The weather is nice today."),
    ]
