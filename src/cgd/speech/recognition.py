"""Turns recorded speech into text with Whisper. Everything runs on this computer."""

import ctypes
import logging
import os
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import Any

import numpy as np

from cgd.domain.errors import SpeechError

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
MAX_SECONDS = 300
PHRASE_SECONDS = 8
SHORT_SECONDS = 2
SPEECH_PAD = 0.2  # seconds kept before and after everything spoken
MODEL = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
# A fixed version, so that the files cannot be exchanged unnoticed.
REVISION = "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
FILES = ("config.json", "preprocessor_config.json", "tokenizer.json", "vocabulary.json")
DEVICES = (("cuda", "int8_float16"), ("cpu", "int8"))


@dataclass(frozen=True)
class Recognised:
    text: str
    confidence: float  # mean logarithm of the probability; 0 is certain
    seconds: float


class SpeechRecognizer:
    """The methods block and are therefore called in a thread. They raise `SpeechError`."""

    def __init__(
        self,
        folder: Path,
        language: str,
        devices: Sequence[tuple[str, str]] = DEVICES,
    ):
        self._folder = folder
        self._language = language
        self._devices = list(devices)
        self._model: Any = None
        self._lock = threading.Lock()

    @property
    def is_installed(self) -> bool:
        return (self._folder / "model.bin").is_file()

    def install(self) -> None:
        """Download the model. This is the only moment at which anything uses the internet."""
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        hub: Any = import_module("huggingface_hub")
        try:
            # The large file last: it marks the model as complete.
            for name in (*FILES, "model.bin"):
                hub.hf_hub_download(MODEL, name, revision=REVISION, local_dir=self._folder)
        except Exception as e:  # the library passes on errors of several others
            raise SpeechError(f"Das Sprachmodell ließ sich nicht laden: {e}") from e

    def prepare(self) -> None:
        """Load the model, which takes a moment. Can run while the user is still speaking."""
        with self._lock:
            self._load()

    def transcribe(self, recording: bytes, hint: str = "") -> str:
        """Like `recognise`, but only the text."""
        return self.recognise(recording, hint).text

    def recognise(self, recording: bytes, hint: str = "") -> Recognised:
        """`recording` is mono, 16 kHz, with 16 bits per sample.

        `hint` is how the recording probably begins, which helps with unusual names.
        """
        if len(recording) % 2 or len(recording) > MAX_SECONDS * SAMPLE_RATE * 2:
            raise SpeechError("Die Aufnahme ist beschädigt oder zu lang.")
        audio = np.frombuffer(recording, "<i2").astype(np.float32) / 32768
        with self._lock:
            while True:
                self._load()
                try:
                    return self._text(audio, hint)
                except RuntimeError as e:
                    # For example because another program needs the GPU memory in the meantime.
                    self._give_up_device(e)

    def _text(self, audio: np.ndarray, hint: str) -> Recognised:
        texts: list[str] = []
        confidence: list[float] = []
        for number, (start, end) in enumerate(_phrases(audio)):
            segments, _ = self._model.transcribe(
                audio[start:end],
                language=self._language or None,
                beam_size=5,
                condition_on_previous_text=False,
                initial_prompt=hint if hint and number == 0 else None,
            )
            for segment in segments:
                if text := segment.text.strip():
                    texts.append(text)
                    confidence.append(segment.avg_logprob)
        mean = sum(confidence) / len(confidence) if confidence else 0.0
        return Recognised(" ".join(texts), mean, len(audio) / SAMPLE_RATE)

    def _load(self) -> None:
        if self._model is not None:
            return
        if not self.is_installed:
            raise SpeechError(
                "Das Sprachmodell fehlt noch. Einmal installieren mit: python cgd.py get-speech"
            )
        while self._devices:
            device, precision = self._devices[0]
            try:
                if device == "cuda":
                    _load_gpu_libraries()
                whisper: Any = import_module("faster_whisper")
                self._model = whisper.WhisperModel(
                    str(self._folder), device=device, compute_type=precision, local_files_only=True
                )
                # Missing libraries or memory only become apparent when it is used.
                self._model.encode(np.zeros((self._model.model.n_mels, 3000), np.float32))
                return
            except (RuntimeError, OSError, ValueError) as e:
                self._give_up_device(e)

    def _give_up_device(self, error: Exception) -> None:
        device, _ = self._devices[0]
        log.warning("Speech recognition does not work on %s: %s", device, error)
        self._model = None
        if len(self._devices) == 1:
            raise SpeechError(f"Die Spracherkennung funktioniert nicht: {error}") from error
        del self._devices[0]


def _load_gpu_libraries() -> None:
    """They are installed as Python packages, where the system would not look for them."""
    for name in ("cublas", "cudnn"):
        spec = find_spec(f"nvidia.{name}")
        for folder in (spec.submodule_search_locations or ()) if spec else ():
            # The library itself loads its other parts from the same folder.
            for path in sorted(Path(folder).glob(f"lib/lib{name}.so.*")):
                ctypes.CDLL(str(path), mode=ctypes.RTLD_GLOBAL)


def speech_parts(
    audio: np.ndarray, pause: float, longest: float = float("inf")
) -> list[tuple[int, int]]:
    """First and last sample of everything spoken, divided at pauses. Runs on the CPU."""
    vad: Any = import_module("faster_whisper.vad")
    options = vad.VadOptions(
        max_speech_duration_s=longest,
        min_silence_duration_ms=int(pause * 1000),
        speech_pad_ms=int(SPEECH_PAD * 1000),
    )
    found = vad.get_speech_timestamps(audio, options)
    return [(int(part["start"]), int(part["end"])) for part in found]


def _phrases(audio: np.ndarray) -> list[tuple[int, int]]:
    """Where somebody speaks, divided at pauses.

    Silence has to go, because Whisper invents sentences for it. And when it gets a recording
    of several minutes at once, it silently leaves out up to a third of the sentences.
    """
    phrases: list[tuple[int, int]] = []
    for start, end in speech_parts(audio, 0.3, 15):
        # Single words are recognised better together with their neighbours. Whole sentences
        # stay separate, because one of them can get lost.
        if phrases:
            before, before_end = phrases[-1]
            is_short = min(before_end - before, end - start) < SHORT_SECONDS * SAMPLE_RATE
            if is_short and end - before <= PHRASE_SECONDS * SAMPLE_RATE:
                start, _ = phrases.pop()
        phrases.append((start, end))
    return phrases
