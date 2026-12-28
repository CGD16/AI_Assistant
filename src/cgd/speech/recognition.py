"""Turns recorded speech into text with Whisper. Everything runs on this computer."""

import ctypes
import logging
import os
import threading
from collections.abc import Sequence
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
MODEL = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
# A fixed version, so that the files cannot be exchanged unnoticed.
REVISION = "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf"
FILES = ("config.json", "preprocessor_config.json", "tokenizer.json", "vocabulary.json")
DEVICES = (("cuda", "int8_float16"), ("cpu", "int8"))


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

    def transcribe(self, recording: bytes) -> str:
        """`recording` is mono, 16 kHz, with 16 bits per sample."""
        if len(recording) % 2 or len(recording) > MAX_SECONDS * SAMPLE_RATE * 2:
            raise SpeechError("Die Aufnahme ist beschädigt oder zu lang.")
        audio = np.frombuffer(recording, "<i2").astype(np.float32) / 32768
        with self._lock:
            while True:
                self._load()
                try:
                    return self._text(audio)
                except RuntimeError as e:
                    # For example because another program needs the GPU memory in the meantime.
                    self._give_up_device(e)

    def _text(self, audio: np.ndarray) -> str:
        texts: list[str] = []
        for start, end in _phrases(audio):
            segments, _ = self._model.transcribe(
                audio[start:end],
                language=self._language or None,
                beam_size=5,
                condition_on_previous_text=False,
            )
            texts += [text for s in segments if (text := s.text.strip())]
        return " ".join(texts)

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


def _phrases(audio: np.ndarray) -> list[tuple[int, int]]:
    """Where somebody speaks, divided at pauses.

    Silence has to go, because Whisper invents sentences for it. And when it gets a recording
    of several minutes at once, it silently leaves out up to a third of the sentences.
    """
    vad: Any = import_module("faster_whisper.vad")
    options = vad.VadOptions(
        max_speech_duration_s=15, min_silence_duration_ms=300, speech_pad_ms=200
    )
    phrases: list[tuple[int, int]] = []
    for part in vad.get_speech_timestamps(audio, options):
        start, end = int(part["start"]), int(part["end"])
        # Single words are recognised better together with their neighbours. Whole sentences
        # stay separate, because one of them can get lost.
        if phrases:
            before, before_end = phrases[-1]
            is_short = min(before_end - before, end - start) < SHORT_SECONDS * SAMPLE_RATE
            if is_short and end - before <= PHRASE_SECONDS * SAMPLE_RATE:
                start, _ = phrases.pop()
        phrases.append((start, end))
    return phrases
