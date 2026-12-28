"""Real speech recognition. `speech.wav` is an artificial voice, not a recording of a person."""

import wave
from pathlib import Path

import pytest

from cgd.speech.recognition import SpeechRecognizer

pytestmark = pytest.mark.gpu
FOLDER = Path.home() / ".local/share/cgd/models/whisper-large-v3-turbo"


@pytest.mark.skipif(not (FOLDER / "model.bin").exists(), reason="needs `cgd get-speech`")
def test_speech_is_recognised_and_silence_is_not():
    with wave.open(str(Path(__file__).with_name("speech.wav"))) as file:
        recording = file.readframes(file.getnframes())
    speech = SpeechRecognizer(FOLDER, "de")
    text = speech.transcribe(recording)
    assert "Firefox" in text and "Wetter in Berlin" in text
    # Used to lose sentences when a recording was recognised as a whole.
    assert speech.transcribe((recording + bytes(16_000)) * 20).count("Berlin") == 20
    assert speech.transcribe(bytes(32_000 * 5)) == ""
