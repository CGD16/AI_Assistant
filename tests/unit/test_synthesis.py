import io
import logging
import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy
import pytest

from cgd.domain.errors import SpeechError
from cgd.speech import synthesis
from cgd.speech.synthesis import SpeechSynthesizer
from cgd.speech.voices import VOICES

np: Any = numpy
RATE = 22_050


class Piper:
    """Stands in for the library: a tenth of a second for every text, silence around it."""

    loaded: list[str] = []
    said: list[tuple[str, str]] = []
    rates: dict[str, int] = {}
    volume: dict[str, float] = {}

    def __init__(self, language: str):
        self.language = language
        self.config = SimpleNamespace(sample_rate=self.rates.get(language, RATE))

    @classmethod
    def load(cls, path: Path) -> "Piper":
        cls.loaded.append(path.name[:2])
        return cls(path.name[:2])

    def synthesize(self, text: str, _: object) -> list[Any]:
        if "kaputt" in text:
            raise RuntimeError("onnx")
        self.said.append((self.language, text))
        tenth = self.config.sample_rate // 10
        sound = np.full(tenth, self.volume.get(self.language, 0.3))
        parts = [np.zeros(3 * tenth), sound, np.zeros(3 * tenth)]
        return [SimpleNamespace(audio_float_array=np.concatenate(parts))]


def install(folder: Path, *languages: str) -> None:
    for language in languages:
        model = folder / VOICES[language].path
        model.parent.mkdir(parents=True, exist_ok=True)
        model.touch()


@pytest.fixture
def voice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SpeechSynthesizer:
    install(tmp_path, *VOICES)
    library: Any = SimpleNamespace(PiperVoice=Piper, SynthesisConfig=SimpleNamespace)
    monkeypatch.setattr(synthesis, "import_module", lambda _: library)  # pyright: ignore
    for kept in (Piper.loaded, Piper.said, Piper.rates, Piper.volume):
        kept.clear()
    return SpeechSynthesizer(tmp_path)


def samples(recording: bytes) -> Any:
    with wave.open(io.BytesIO(recording)) as file:
        assert file.getframerate() == RATE
        return np.frombuffer(file.readframes(file.getnframes()), "<i2") / 32767


def test_the_rewritten_text_is_spoken_and_the_voices_loaded_once(voice: SpeechSynthesizer):
    for _ in range(2):
        voice.speak("**5 %**")
    assert Piper.said == [("de", "5 Prozent.")] * 2
    assert sorted(Piper.loaded) == sorted(VOICES)


def test_each_part_is_spoken_by_the_voice_of_its_language(voice: SpeechSynthesizer):
    voice.speak("Ich habe das Deployment im Ordner Documents gestartet.")
    assert Piper.said == [
        ("de", "Ich habe das,"),
        ("en", "Deployment,"),
        ("de", "im Ordner,"),
        ("en", "Documents,"),
        ("de", "gestartet."),
    ]


@pytest.mark.parametrize("rate", [RATE, 16_000])
def test_the_change_of_the_voice_is_short_and_even(voice: SpeechSynthesizer, rate: int):
    Piper.rates["en"] = rate
    Piper.volume.update(de=synthesis.LOUDNESS, en=0.05)
    sound = samples(voice.speak("Das Deployment läuft."))
    loud = np.flatnonzero(np.abs(sound) > 0.01)
    gaps = np.diff(loud)
    assert len(gaps[gaps > 1]) == 2
    assert max(gaps) < 0.1 * RATE
    quiet, noisy = np.percentile(np.abs(sound[loud]), (5, 95))
    assert noisy - quiet < 0.02


def test_a_missing_voice_is_replaced_by_the_german_one(
    voice: SpeechSynthesizer, tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    (tmp_path / VOICES["en"].path).unlink()
    assert voice.is_installed and not voice.is_complete
    with caplog.at_level(logging.WARNING):
        for _ in range(2):
            voice.speak("Das Deployment läuft.")
    assert Piper.said == [("de", "Das Deployment läuft.")] * 2
    assert len(caplog.records) == 1


def test_only_missing_voices_are_downloaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    install(tmp_path, "de")
    names: list[str] = []

    def download(_: str, name: str, **options: object) -> None:
        names.append(name)

    hub: Any = SimpleNamespace(hf_hub_download=download)
    monkeypatch.setattr(synthesis, "import_module", lambda _: hub)  # pyright: ignore
    SpeechSynthesizer(tmp_path).install()
    english = VOICES["en"].path
    assert names == [f"{english}.json", english]


def test_nothing_to_say_needs_no_voice(voice: SpeechSynthesizer):
    assert voice.speak("---\n") == b""
    assert Piper.loaded == []


def test_errors_are_explained(voice: SpeechSynthesizer, tmp_path: Path):
    with pytest.raises(SpeechError, match="nicht vorlesen"):
        voice.speak("kaputt")
    with pytest.raises(SpeechError, match="get-speech"):
        SpeechSynthesizer(tmp_path / "leer").speak("Hallo")
