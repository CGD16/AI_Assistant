"""Reads text aloud with Piper. Everything runs on this computer, without the GPU."""

import io
import os
import threading
import wave
from importlib import import_module
from pathlib import Path
from typing import Any

from cgd.domain.errors import SpeechError
from cgd.speech.reading import speakable

REPOSITORY = "rhasspy/piper-voices"
# A fixed version, so that the files cannot be exchanged unnoticed.
REVISION = "21413ff6fd1e18dd66ab111ba5f0b111d8a7f55c"
VOICE = "de/de_DE/thorsten/high/de_DE-thorsten-high.onnx"
MAX_CHARACTERS = 2000


class SpeechSynthesizer:
    """The methods block and are therefore called in a thread. They raise `SpeechError`."""

    def __init__(self, folder: Path):
        self._model = folder / VOICE
        self._folder = folder
        self._voice: Any = None
        self._lock = threading.Lock()

    @property
    def is_installed(self) -> bool:
        return self._model.is_file()

    def install(self) -> None:
        """Download the voice. This is the only moment at which anything uses the internet."""
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        hub: Any = import_module("huggingface_hub")
        try:
            # The large file last: it marks the voice as complete.
            for name in (f"{VOICE}.json", VOICE):
                hub.hf_hub_download(REPOSITORY, name, revision=REVISION, local_dir=self._folder)
        except Exception as e:  # the library passes on errors of several others
            raise SpeechError(f"Die Stimme ließ sich nicht laden: {e}") from e

    def speak(self, markdown: str) -> bytes:
        """A WAV file. Empty if the text contains nothing that can be read aloud."""
        text = speakable(markdown)
        if not text:
            return b""
        with self._lock:
            try:
                if self._voice is None:
                    self._voice = self._load()
                result = io.BytesIO()
                with wave.open(result, "wb") as file:
                    self._voice.synthesize_wav(text, file)
            except SpeechError:
                raise
            except Exception as e:  # the library documents no errors of its own
                raise SpeechError(f"Der Text ließ sich nicht vorlesen: {e}") from e
        return result.getvalue()

    def _load(self) -> Any:
        if not self.is_installed:
            raise SpeechError("Die Stimme fehlt noch. Lade sie mit: python cgd.py get-speech")
        return import_module("piper_tts").PiperVoice.load(self._model)
