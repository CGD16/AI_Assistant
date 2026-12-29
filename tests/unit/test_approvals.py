import pytest

from cgd.domain.approvals import Spoken, spoken_answer


@pytest.mark.parametrize(
    "text",
    [
        *("Ja.", "Ja, mach das!", "Ja bitte.", "Mach es.", "Okay, mach das.", "Führe das aus."),
        *("Einverstanden.", "Ja genau, tu das bitte.", "Yes, do it."),
    ],
)
def test_yes(text: str):
    assert spoken_answer(text) == Spoken("once")


@pytest.mark.parametrize("text", ["Erlauben", "Ja, erlauben.", "Ich erlaube das.", "Bestätigen!"])
def test_permitting_explicitly(text: str):
    assert spoken_answer(text) == Spoken("once", is_explicit=True)


@pytest.mark.parametrize(
    ("text", "is_explicit"),
    [
        ("Nur für diese Aufgabe erlauben.", True),
        ("Für diese Sitzung erlauben", True),
        ("Ja, für diese Aufgabe.", False),
        ("Erlaube es für die ganze Aufgabe.", True),
        ("Allow for this task", True),
    ],
)
def test_for_the_task(text: str, is_explicit: bool):
    assert spoken_answer(text) == Spoken("task", is_explicit)


@pytest.mark.parametrize(
    "text",
    [
        *("Ablehnen.", "Nein!", "Abbrechen", "Brich ab.", "Nein, danke.", "Nicht erlauben."),
        *("Nein, das will ich nicht.", "Lieber nicht.", "Lehne das ab.", "Ja, nein, nicht machen."),
    ],
)
def test_no(text: str):
    spoken = spoken_answer(text)
    # Saying both is not a yes in any case.
    assert spoken == Spoken("deny") or (spoken is None and text.startswith("Ja"))


@pytest.mark.parametrize(
    "text",
    [
        *("", "...", "Okay.", "Genau.", "Klar.", "Bitte.", "Hm.", "Vielen Dank.", "Hey CGD."),
        *("Erlauben?", "Darf ich das erlauben?", "Kannst du das erlauben", "Was heißt erlauben?"),
        "Ja, aber nur wenn die Datei leer ist.",
        "Ja, lösche alles.",
        "Immer erlauben.",
        "Alles erlauben.",
        "Er sagte, ich soll das erlauben.",
        "Ja, das Wetter war gestern schön.",
        "Das kann ich mir nicht erlauben, sagte der Minister.",
        "Ja, warte.",
        "Ja, stopp.",
        "Stopp!",
        "ja " * 11,
    ],
)
def test_everything_else_is_no_answer(text: str):
    assert spoken_answer(text) is None
