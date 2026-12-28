"""Decides in the conversation mode whether a sound is meant for the assistant.

Whisper also finds words in coughing and laughing, such as "Vielen Dank." for half a second of
it. The limits come from a comparison of such recordings with short sentences.
"""

import re
from collections import deque
from difflib import SequenceMatcher

from cgd.speech.reading import speakable
from cgd.speech.recognition import SPEECH_PAD, Recognised

MAX_CHARACTERS_PER_SECOND = 45  # without the silence before and after; nobody speaks faster
OWN_VOICE_SHARE = 0.6
KEPT_PARTS = 8  # a few sentences are prepared before they are said

_WORD = re.compile(r"\w+")
_HESITATION = re.compile(
    r"\W*(?:(?:[äöe]h+m*|e?h+m+|m+h*m*|[aäoöu]+h+|(?:h[aäeoöu]+h?)+|puh|tja|hach|ups)\W*)+",
    re.IGNORECASE,
)
# What humming is taken for. Nobody asks this as a whole question.
_FRAGMENTS = frozenset(
    {
        "aber", "also", "am", "da", "dann", "das", "denn", "der", "die", "ding", "ein", "es", "hey",
        "ich", "im", "in", "ist", "mal", "nun", "oder", "sie", "so", "um", "und", "war", "werde",
    }
)  # fmt: skip
# Shows that somebody is listening, and does not mean that the assistant should stop.
_LISTENING = frozenset(
    {
        "ach", "aha", "alles", "danke", "echt", "genau", "gut", "interessant", "ja", "jo", "klar",
        "krass", "na", "oh", "okay", "ok", "richtig", "schön", "sehr", "so", "stimmt", "super",
        "toll", "verstanden", "verstehe", "vielen", "dank", "wow", "ich",
    }
)  # fmt: skip
_OBJECTIONS = frozenset({"nein", "nee", "doch", "falsch", "quatsch", "wieso", "warum", "was"})


def _words(text: str) -> list[str]:
    return [word.casefold() for word in _WORD.findall(text)]


def is_meant(heard: Recognised) -> bool:
    """Whether these are words, and not a cough, a laugh or "ähm"."""
    words = _words(heard.text)
    if not words or _HESITATION.fullmatch(heard.text):
        return False
    if len(words) > 1 and len(set(words)) == 1:
        return False  # "Oh, oh, oh."
    if len(heard.text) > MAX_CHARACTERS_PER_SECOND * max(0.05, heard.seconds - 2 * SPEECH_PAD):
        return False
    if len(words) == 1:
        return words[0] not in _FRAGMENTS and heard.confidence > -0.75
    return heard.confidence > (-0.65 if len(words) < 4 else -0.9)


def is_interruption(heard: Recognised) -> bool:
    """Stricter, for the time in which the assistant speaks or works."""
    words = _words(heard.text)
    if not is_meant(heard) or all(word in _LISTENING for word in words):
        return False
    return len(words) > 1 or words[0] in _OBJECTIONS


class OwnVoice:
    """Remembers what the assistant is saying, in case the microphone hears it."""

    def __init__(self) -> None:
        self._parts: deque[list[str]] = deque(maxlen=KEPT_PARTS)

    def add(self, markdown: str) -> None:
        # Whisper writes numbers as digits or as words, so both count.
        self._parts.append(_words(markdown))
        self._parts.append(_words(speakable(markdown)))

    def contains(self, text: str) -> bool:
        words = _words(text)
        said = [word for part in self._parts for word in part]
        blocks = SequenceMatcher(None, words, said, autojunk=False).get_matching_blocks()
        # Single words also occur in a question about what was just said.
        same = sum(b.size for b in blocks if b.size > 1 or b.size == len(words))
        return bool(words) and same / len(words) >= OWN_VOICE_SHARE
