import pytest

from cgd.speech.conversation import OwnVoice, is_interruption, is_meant
from cgd.speech.recognition import Recognised


# As Whisper recognised real recordings of coughing, sneezing, laughing and humming.
@pytest.mark.parametrize(
    ("text", "confidence", "seconds"),
    [
        ("Vielen Dank.", -0.92, 0.5),
        ("Vielen Dank.", -0.52, 0.4),
        ("Das war's für heute.", -1.03, 0.4),
        ("WDR mediagroup GmbH im Auftrag des WDR", -0.56, 0.5),
        ("Bis zum nächsten Mal.", -0.61, 0.4),
        ("Höh-höh-höh-höh.", -0.92, 0.8),
        ("Oh, oh, oh, oh.", -0.68, 1.4),
        ("Ha ha ha.", -0.88, 0.5),
        ("Ja, das ist hier.", -0.99, 0.6),
        ("Ja.", -1.15, 0.5),
        ("Dann", -0.58, 0.7),
    ],
)
def test_noises_are_not_meant(text: str, confidence: float, seconds: float):
    assert not is_meant(Recognised(text, confidence, seconds))


@pytest.mark.parametrize(
    ("text", "confidence", "seconds", "interrupts"),
    [
        ("Nein, ich meinte Italien.", -0.16, 2.2, True),
        ("Und in Berlin?", -0.48, 0.9, True),
        ("Kürzer bitte.", -0.56, 1.0, True),
        ("Nein.", -0.66, 1.0, True),
        ("Ja.", -0.68, 0.8, False),
        ("Paris.", -0.69, 0.8, False),
        ("Ja, genau, stimmt.", -0.2, 1.5, False),
    ],
)
def test_words_are_meant_but_not_all_interrupt(
    text: str, confidence: float, seconds: float, interrupts: bool
):
    heard = Recognised(text, confidence, seconds)
    assert is_meant(heard)
    assert is_interruption(heard) is interrupts


def test_own_voice_is_recognised_even_if_misheard():
    voice = OwnVoice()
    voice.add("Der Turm ist **330 m** hoch und steht in Paris.")
    voice.add("Er wurde 1889 gebaut.")
    assert voice.contains("Der Turm ist 330 Meter hoch und steht")
    assert voice.contains("und steht in Baris er wurde")
    assert voice.contains("gebaut")
    assert not voice.contains("Und wie hoch ist der Turm in Berlin?")
    assert not voice.contains("Steht der wirklich in Lyon?")
    assert not OwnVoice().contains("Paris")
