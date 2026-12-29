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


@pytest.mark.parametrize(
    "text",
    [
        "Du bekommst meine Erlaubnis. Ja, mach das.",
        "Ja, du hast meine Erlaubnis.",
        "Ich gebe dir hiermit die Erlaubnis. Du darfst das jetzt machen. Danke!",
        "Okay, das darfst du.",
        "Du darfst das gerne machen.",
        "Erlaubnis erteilt.",
        "Ja, gut. Ich bestätige das. Leg los.",
    ],
)
def test_permitting_in_other_words_and_several_sentences(text: str):
    assert spoken_answer(text) == Spoken("once", is_explicit=True)


@pytest.mark.parametrize(
    "text",
    [
        *("Leg los.", "Mach ruhig weiter.", "Nur zu!", "Von mir aus.", "Das ist in Ordnung."),
        *("Ich stimme zu.", "Ich habe nichts dagegen.", "Du kannst das gerne machen."),
        *("Ja, klar. Das geht in Ordnung. Mach weiter.", "Ich bin damit einverstanden."),
        "Mach das bitte.",
    ],
)
def test_agreeing_in_other_words(text: str):
    assert spoken_answer(text) == Spoken("once")


@pytest.mark.parametrize(
    "text",
    ["Du darfst das für diese Aufgabe machen.", "Ja. Du hast die Erlaubnis für die ganze Aufgabe."],
)
def test_permitting_the_task_in_other_words(text: str):
    assert spoken_answer(text) == Spoken("task", is_explicit=True)


@pytest.mark.parametrize(
    "text",
    [
        *(
            "Du darfst das nicht.",
            "Du bekommst meine Erlaubnis nicht.",
            "Das ist nicht in Ordnung.",
        ),
        *("Du hast keine Erlaubnis. Lass das.", "Ich stimme nicht zu.", "Nein. Mach das nicht."),
        "Keine Freigabe.",
        *("Ich bin nicht einverstanden.", "Mach nicht weiter.", "Auf keinen Fall."),
    ],
)
def test_refusing_in_other_words(text: str):
    assert spoken_answer(text) == Spoken("deny")


@pytest.mark.parametrize(
    "text",
    [
        *("Hast du meine Erlaubnis", "Darfst du das machen", "Kannst du das machen", "In Ordnung."),
        *("Du darfst alles machen.", "Du darfst das, wenn ich weg bin.", "Du hast die Freigabe?"),
        *("Er hat die Erlaubnis bekommen. Ja, mach das.", "Ja, mach das morgen.", "Alles klar."),
        *("Ja, mach das. Nein, doch nicht.", "Du darfst jetzt die Braut küssen.", "Super, danke."),
        *("Ja. Darfst du das", "Die Freigabe.", "Ja, du kannst das vergessen."),
        "Ja, mach das. Und jetzt zum Wetter.",
    ],
)
def test_similar_sentences_are_no_answer(text: str):
    assert spoken_answer(text) is None


@pytest.mark.parametrize("text", ["Für diese Sitzung erlauben", "Du darfst das in dieser Sitzung."])
def test_for_the_session(text: str):
    assert spoken_answer(text) == Spoken("session", is_explicit=True)
