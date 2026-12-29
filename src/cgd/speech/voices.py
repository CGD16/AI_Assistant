"""Which voice speaks which language. This is the only place to change to add or exchange one.

The key is the language code. Every language listed here is also recognised inside a text, so a
further one needs a line here and `python cgd.py get-speech`, for example:

    "fr": Voice("fr/fr_FR/siwis/medium/fr_FR-siwis-medium.onnx"),
    "es": Voice("es/es_ES/davefx/medium/es_ES-davefx-medium.onnx"),

All voices: https://huggingface.co/rhasspy/piper-voices (check the licence in the MODEL_CARD).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Voice:
    path: str
    """Of the model in the repository of the Piper voices."""
    length: float = 1.0
    """Below 1 the voice speaks faster, above 1 more slowly."""
    variation: float | None = None
    """How lively it speaks. A calm voice disturbs less in the middle of a sentence."""


# The language of the assistant. It is used whenever a text does not clearly say otherwise.
MAIN_LANGUAGE = "de"

VOICES: dict[str, Voice] = {
    "de": Voice("de/de_DE/thorsten/high/de_DE-thorsten-high.onnx"),
    # Of the free English voices, this one is closest to the pitch of the German one.
    "en": Voice("en/en_US/john/medium/en_US-john-medium.onnx", length=0.9, variation=0.4),
}
