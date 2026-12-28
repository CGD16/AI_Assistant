from pathlib import Path
from typing import Any

import pytest

from cgd.domain.errors import SpeechError
from cgd.speech import recognition
from cgd.speech.recognition import SpeechRecognizer


class Whisper:
    """Stands in for the library; fails on the devices it is told to."""

    broken: set[str] = set()
    failing: set[str] = set()

    def __init__(self, _: str, device: str, **options: Any):
        self.device = device
        self.model = type("Model", (), {"n_mels": 4})()

    def encode(self, _: Any) -> None:
        if self.device in self.broken:
            raise RuntimeError("Library libcublas.so.12 is not found")

    def transcribe(self, audio: Any, **options: Any) -> tuple[list[Any], None]:
        if self.device in self.failing:
            raise RuntimeError("CUDA failed with error out of memory")
        texts = (f" {self.device}", " ", f" {len(audio)} {max(audio):.1f}")
        return [type("Segment", (), {"text": text, "avg_logprob": -0.2})() for text in texts], None


@pytest.fixture
def speech(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SpeechRecognizer:
    (tmp_path / "model.bin").touch()

    def find(audio: Any, _: Any) -> list[dict[str, int]]:
        return [{"start": 0, "end": len(audio)}] if len(audio) < 100 else parts

    parts = [
        {"start": s * 16_000, "end": e * 16_000} for s, e in ((1, 2), (3, 7), (8, 10), (11, 24))
    ]
    library = type(
        "Library", (), {"WhisperModel": Whisper, "VadOptions": dict, "get_speech_timestamps": find}
    )
    monkeypatch.setattr(recognition, "import_module", lambda _: library)  # pyright: ignore
    monkeypatch.setattr(recognition, "_load_gpu_libraries", lambda: None)
    monkeypatch.setattr(Whisper, "broken", set[str]())
    monkeypatch.setattr(Whisper, "failing", set[str]())
    return SpeechRecognizer(tmp_path, "de")


HALF = (16384).to_bytes(2, "little") * 3


def test_samples_are_converted_and_segments_joined(speech: SpeechRecognizer):
    assert speech.transcribe(HALF) == "cuda 3 0.5"


def test_long_recordings_are_divided_at_pauses(speech: SpeechRecognizer):
    text = speech.transcribe(bytes(32_000 * 25))
    assert text == f"cuda {6 * 16_000} 0.0 cuda {2 * 16_000} 0.0 cuda {13 * 16_000} 0.0"


@pytest.mark.parametrize("moment", ["broken", "failing"])
def test_processor_takes_over_when_the_gpu_fails(
    speech: SpeechRecognizer, monkeypatch: pytest.MonkeyPatch, moment: str
):
    monkeypatch.setattr(Whisper, moment, {"cuda"})
    assert speech.transcribe(HALF) == "cpu 3 0.5"
    monkeypatch.setattr(Whisper, moment, {"cuda", "cpu"})
    if moment == "failing":
        for _ in range(2):
            with pytest.raises(SpeechError, match="funktioniert nicht"):
                speech.transcribe(HALF)


def test_unusable_recordings_and_missing_model(speech: SpeechRecognizer, tmp_path: Path):
    for recording in (b"x", bytes(32_000 * 301)):
        with pytest.raises(SpeechError, match="beschädigt oder zu lang"):
            speech.transcribe(recording)
    with pytest.raises(SpeechError, match="get-speech"):
        SpeechRecognizer(tmp_path / "leer", "de").prepare()
