import re
import time

import pytest

from cgd.speech.languages import divide, sentences


def mark(text: str, *languages: str) -> str:
    """The foreign parts in brackets, such as "Das [en:Deployment] läuft."."""
    known = languages or ("de", "en")
    parts = [
        part for sentence in sentences(text, known, "de") for part in divide(sentence, known, "de")
    ]
    assert "".join(part.text for part in parts) == text
    return "".join(
        part.text
        if part.language == "de"
        else re.sub(r"^(\s*)(.*?)([\s.!?]*)$", rf"\1[{part.language}:\2]\3", part.text)
        for part in parts
    )


@pytest.mark.parametrize(
    "marked",
    [
        "Ich habe das [en:Deployment] im Ordner [en:Documents] gestartet.",
        "Der [en:Branch] wurde nach dem [en:Pull Request] gelöscht.",
        "Öffne bitte [en:Visual Studio Code] und danach die [en:Settings].",
        "Ich habe dir eine [en:Release Note] geschrieben.",
        "Die Datei [en:report.py] liegt im [en:Backup].",
        "Der [en:PullRequest] ist fertig.",
        "Schreib es in [en:LibreOffice Writer] oder so.",
        "Die Meldung lautet [en:Add login page].",
        "Drück die [en:Enter]-Taste.",
        "Das [en:Machine-Learning]-Modell braucht mehr Speicher.",
        "Der Film [en:The Lord of the Rings] ist lang.",
    ],
)
def test_english_terms_in_german_sentences(marked: str):
    assert mark(re.sub(r"\[en:([^\]]+)\]", r"\1", marked)) == marked


@pytest.mark.parametrize(
    "text",
    [
        "Die Dateien sind in der Mappe, also hat man an alle gedacht.",
        "Der Hut war rot, das Handy lag am Boot und die Hand tat weh.",
        "Er hat das Gift in die Wand gefüllt, so will es die Art.",
        "Die Note ist gut, bring mir bitte das Material her.",
        "Das ist der Kern des Problems, sagt der Plan.",
        "CGD speichert die PDF auf dem USB-Stick.",
        "Software und Computer kennt jeder.",
        "Also gut.",
        "In der Tat!",
    ],
)
def test_german_words_that_look_english_do_not_switch(text: str):
    assert mark(text) == text


def test_shared_words_between_english_terms_stay_german():
    assert mark("Das Deployment in Documents läuft.") == (
        "Das [en:Deployment] in [en:Documents] läuft."
    )


@pytest.mark.parametrize(
    "text",
    [
        "The weather is getting worse this weekend.",
        "To be or not to be, that is the question.",
        "The war will end in May, so what?",
        "She got on the train and went to Berlin.",
    ],
)
def test_english_sentences_are_not_interrupted(text: str):
    assert [part.language for part in sentences(text, ("de", "en"), "de")] == ["en"]
    assert mark(text).startswith("[en:") and mark(text).count("[") == 1


def test_each_sentence_has_its_own_language():
    text = "Hier ist die Antwort. The weather is nice today. Danach regnet es."
    assert mark(text) == "Hier ist die Antwort. [en:The weather is nice today]. Danach regnet es."


def test_further_languages_are_recognised_as_soon_as_they_have_a_voice():
    text = "Er sagte dann. Je ne sais pas pourquoi elle est partie."
    marked = "Er sagte dann. [fr:Je ne sais pas pourquoi elle est partie]."
    assert mark(text, "de", "en", "fr", "es") == marked
    assert mark("Das Deployment läuft.", "de") == "Das Deployment läuft."


@pytest.mark.parametrize("part", ["the ", "The", "a.", "in ", "(", "Deployment, ", "ä", " "])
def test_strange_text_does_not_take_long(part: str):
    start = time.perf_counter()
    mark(part * (2000 // len(part)))
    assert time.perf_counter() - start < 0.5
