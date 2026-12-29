"""Reads text aloud with Piper. Everything runs on this computer, without the GPU.

Every language has a voice of its own. A text in several languages is spoken in parts, which are
joined to one recording, so that the change is heard as little as possible.
"""

import io
import logging
import os
import re
import threading
import wave
from importlib import import_module
from pathlib import Path
from typing import Any

import numpy

from cgd.domain.errors import SpeechError
from cgd.speech.languages import Segment
from cgd.speech.reading import segments
from cgd.speech.voices import MAIN_LANGUAGE, VOICES

REPOSITORY = "rhasspy/piper-voices"
# A fixed version, so that the files cannot be exchanged unnoticed.
REVISION = "21413ff6fd1e18dd66ab111ba5f0b111d8a7f55c"
MAX_CHARACTERS = 2000
LOUDNESS = 0.185  # of the main voice where it is not silent; the others are brought to it
SILENCE = 0.01
MARGIN = 0.02  # seconds that are kept around a part, for quiet sounds such as "f"
# Seconds between two parts, depending on how the first one ends.
PAUSES = ((".!?", 0.3), (",;:", 0.12), ("", 0.04))

np: Any = numpy
logger = logging.getLogger(__name__)


class SpeechSynthesizer:
    """The methods block and are therefore called in a thread. They raise `SpeechError`."""

    def __init__(self, folder: Path):
        self._folder = folder
        self._voices: dict[str, Any] = {}
        self._lock = threading.Lock()

    def _languages(self) -> list[str]:
        """Those whose voice is installed. The others are read by the voice of the sentence."""
        return [code for code, voice in VOICES.items() if (self._folder / voice.path).is_file()]

    @property
    def is_installed(self) -> bool:
        """The main voice is enough to read aloud."""
        return MAIN_LANGUAGE in self._languages()

    @property
    def is_complete(self) -> bool:
        return len(self._languages()) == len(VOICES)

    def install(self) -> None:
        """Download missing voices. This is the only moment at which anything uses the internet."""
        os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
        hub: Any = import_module("huggingface_hub")
        missing = [voice.path for code, voice in VOICES.items() if code not in self._languages()]
        try:
            for path in missing:
                # The large file last: it marks the voice as complete.
                for name in (f"{path}.json", path):
                    hub.hf_hub_download(REPOSITORY, name, revision=REVISION, local_dir=self._folder)
        except Exception as e:  # the library passes on errors of several others
            raise SpeechError(f"Die Stimme ließ sich nicht laden: {e}") from e

    def speak(self, markdown: str) -> bytes:
        """A WAV file. Empty if the text contains nothing that can be read aloud."""
        languages = self._languages()
        parts = segments(markdown, languages)
        if not parts:
            return b""
        with self._lock:
            try:
                if not self._voices:
                    self._load(languages)
                rate = self._voices[MAIN_LANGUAGE].config.sample_rate
                samples = self._record(parts, rate)
                result = io.BytesIO()
                with wave.open(result, "wb") as file:
                    file.setparams((1, 2, rate, 0, "NONE", ""))
                    file.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
            except SpeechError:
                raise
            except Exception as e:  # the library documents no errors of its own
                raise SpeechError(f"Der Text ließ sich nicht vorlesen: {e}") from e
        return result.getvalue()

    def _load(self, languages: list[str]) -> None:
        if MAIN_LANGUAGE not in languages:
            raise SpeechError("Die Stimme fehlt noch. Lade sie mit: python cgd.py get-speech")
        if missing := VOICES.keys() - languages:
            logger.warning("No voice for %s. Run: python cgd.py get-speech", sorted(missing))
        library = import_module("piper_tts")
        # All at once: otherwise, the first foreign word would interrupt an answer.
        self._voices = {
            code: library.PiperVoice.load(self._folder / VOICES[code].path) for code in languages
        }

    def _record(self, parts: list[Segment], rate: int) -> Any:
        pieces: list[Any] = []
        for i, part in enumerate(parts):
            is_last = i == len(parts) - 1
            text = part.text.strip()
            if not is_last:
                text = re.sub(r"[\s(\[„“\"»«'-]+$", "", text)
            if not is_last and text[-1:].isalnum():
                text += ","  # the voice must not sound as if the sentence ended here
            samples = self._say(text, part.language, rate)
            if part.language != MAIN_LANGUAGE:
                samples = _even(samples)
            pieces.append(_trim(samples, rate, start=i > 0, end=not is_last))
            if not is_last:
                ending = part.text.rstrip()[-1:]
                pause = next(seconds for signs, seconds in PAUSES if ending in signs or not signs)
                pieces.append(np.zeros(int(pause * rate), dtype=np.float32))
        return np.concatenate(pieces)

    def _say(self, text: str, language: str, rate: int) -> Any:
        voice, wanted = self._voices[language], VOICES[language]
        config = import_module("piper_tts").SynthesisConfig(
            length_scale=wanted.length if wanted.length != 1 else None,
            noise_scale=wanted.variation,
            noise_w_scale=wanted.variation,
        )
        chunks = [chunk.audio_float_array for chunk in voice.synthesize(text, config)]
        samples = np.concatenate(chunks) if chunks else np.zeros(0, dtype=np.float32)
        own = voice.config.sample_rate
        if own == rate:
            return samples
        positions = np.arange(0, len(samples), own / rate)
        return np.interp(positions, np.arange(len(samples)), samples)


def _even(samples: Any) -> Any:
    loud = samples[np.abs(samples) > 2 * SILENCE]
    if not len(loud):
        return samples
    gain = LOUDNESS / np.sqrt(np.mean(loud**2))
    return samples * min(gain, 1 / np.max(np.abs(loud)))


def _trim(samples: Any, rate: int, *, start: bool, end: bool) -> Any:
    """Remove the silence with which the voice begins and ends."""
    loud = np.flatnonzero(np.abs(samples) > SILENCE)
    if not len(loud):
        return samples
    margin = int(MARGIN * rate)
    first = max(0, loud[0] - margin) if start else 0
    last = loud[-1] + margin if end else len(samples)
    return samples[first:last]
