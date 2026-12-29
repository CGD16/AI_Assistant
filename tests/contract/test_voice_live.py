"""The real voice. Speech recognition listens to it and has to understand what was written."""

import io
import wave
from pathlib import Path
from typing import Any

import numpy
import pytest

from cgd.speech.listening import NameListener
from cgd.speech.recognition import SAMPLE_RATE, SpeechRecognizer
from cgd.speech.synthesis import SpeechSynthesizer

pytestmark = pytest.mark.gpu
MODELS = Path.home() / ".local/share/cgd/models"
np: Any = numpy
VOICE = SpeechSynthesizer(MODELS / "piper-voices")
SPEECH = SpeechRecognizer(MODELS / "whisper-large-v3-turbo", "de")


needs_models = pytest.mark.skipif(
    not (VOICE.is_installed and SPEECH.is_installed), reason="needs `cgd get-speech`"
)


def record(text: str) -> bytes:
    with wave.open(io.BytesIO(VOICE.speak(text))) as file:
        rate = file.getframerate()
        samples = np.frombuffer(file.readframes(file.getnframes()), "<i2")
    positions = np.arange(0, len(samples), rate / SAMPLE_RATE)
    return np.interp(positions, np.arange(len(samples)), samples).astype("<i2").tobytes()


@needs_models
def test_the_voice_is_understood():
    text = SPEECH.transcribe(
        record(
            "- Der **Termin** ist am 28.12. um 9:30 Uhr.\n- Es sind z. B. 1.234 Äpfel bei 12 °C."
        )
    )
    for expected in ("28. Dezember", "zum Beispiel", "1234", "12 Grad"):
        assert expected in text.replace("1.234", "1234"), text


@needs_models
def test_the_assistant_hears_its_name_and_ignores_other_speech():
    def commands(text: str) -> list[str]:
        listener = NameListener(SPEECH, "CGD")
        # The voice sounds a little different every time.
        for _ in range(6):
            sound = record(text) + bytes(SAMPLE_RATE * 6)
            for start in range(0, len(sound), 9600):
                if (heard := listener.hear(sound[start : start + 9600])) and heard.command:
                    found.append(heard.command)
        return found

    found: list[str] = []
    for name in ("Hallo CGD", "CGD"):
        found.clear()
        called = commands(f"{name}, welche Dateien liegen in meinen Downloads?")
        assert sum("Dateien" in command for command in called) >= 4, (name, called)
    found.clear()
    assert commands("Hallo zusammen, die Sitzung beginnt gleich.") == []


@needs_models
@pytest.mark.skipif(not VOICE.is_complete, reason="needs `cgd get-speech`")
def test_english_terms_are_understood_in_a_german_sentence():
    sentence = "Der Branch wurde nach dem Pull Request gelöscht, und die Settings sind neu."
    heard = [SPEECH.transcribe(record(sentence)).lower().replace("-", " ") for _ in range(5)]
    for expected in ("branch", "pull request", "settings", "gelöscht"):
        assert sum(expected in text for text in heard) >= 3, (expected, heard)
