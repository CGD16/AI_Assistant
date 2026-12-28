import io
import wave
from pathlib import Path
from typing import Any

import pytest

from cgd.domain.errors import SpeechError
from cgd.speech import synthesis
from cgd.speech.synthesis import VOICE, SpeechSynthesizer


class Piper:
    """Stands in for the library; every character becomes one sample."""

    loaded = 0

    @classmethod
    def load(cls, _: Path) -> "Piper":
        cls.loaded += 1
        return cls()

    def synthesize_wav(self, text: str, file: wave.Wave_write) -> None:
        if "kaputt" in text:
            raise RuntimeError("onnx")
        file.setparams((1, 2, 22_050, 0, "NONE", ""))
        file.writeframes(bytes(2 * len(text)))


@pytest.fixture
def voice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SpeechSynthesizer:
    (tmp_path / VOICE).parent.mkdir(parents=True)
    (tmp_path / VOICE).touch()
    library: Any = type("Library", (), {"PiperVoice": Piper})
    monkeypatch.setattr(synthesis, "import_module", lambda _: library)  # pyright: ignore
    monkeypatch.setattr(Piper, "loaded", 0)
    return SpeechSynthesizer(tmp_path)


def test_the_rewritten_text_is_spoken_and_the_voice_loaded_once(voice: SpeechSynthesizer):
    for _ in range(2):
        with wave.open(io.BytesIO(voice.speak("**5 %**"))) as file:
            assert file.getnframes() == len("5 Prozent.")
    assert Piper.loaded == 1


def test_nothing_to_say_needs_no_voice(voice: SpeechSynthesizer):
    assert voice.speak("---\n") == b""
    assert Piper.loaded == 0


def test_errors_are_explained(voice: SpeechSynthesizer, tmp_path: Path):
    with pytest.raises(SpeechError, match="nicht vorlesen"):
        voice.speak("kaputt")
    with pytest.raises(SpeechError, match="get-speech"):
        SpeechSynthesizer(tmp_path / "leer").speak("Hallo")
