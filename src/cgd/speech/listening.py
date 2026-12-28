"""Waits for "Hey CGD" in a continuous recording, which is never stored.

There is no ready-made model for this name. Therefore every phrase that ends with a pause is
recognised with Whisper, on this computer, and forgotten unless it begins with the name.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from cgd.speech.recognition import SAMPLE_RATE, SPEECH_PAD, SpeechRecognizer, speech_parts

GREETING = (
    r"(?:hallo|hallöchen|hello|hey|hei|he|ey|hi|hai|high|na|moin(?:\W+moin)?|servus|tach|yo|okay|ok"
    r"|o\.k\.|grüß\W+(?:dich|gott)|(?:guten?\W+)?(?:morgen|tag|abend))"
)
PAUSE_SECONDS = 0.8  # after this, a phrase is recognised; the question may still go on
KEPT_SECONDS = 0.5  # before speech is noticed, so that its beginning is not cut off
MAX_PHRASE_SECONDS = 30
MAX_QUESTION_SECONDS = 60  # for example because a television goes on talking
COMMAND_SECONDS = 8  # how long to wait for the question after the name alone

# What Whisper is told to expect if it did not recognise the name by itself. This makes the name
# far more likely to be recognised, but also turns "CDU" into "CGD" now and then, and sometimes
# Whisper leaves the name out, as if the hint had already said it. See ARCHITECTURE.md.
HINTS = ("Hi {0}, hey {0}, hallo {0}.", "Hey {0}, na {0}, okay {0}.")
MAX_NAME_WORDS = 5  # "Guten Morgen, sie geht er" is as long as the name alone can get

# How German pronounces single letters, for names such as CGD.
_LETTERS = {
    **{"A": "a", "B": "be", "C": "ze", "D": "de", "E": "e", "F": "ef", "G": "ge", "H": "ha"},
    **{"I": "i", "J": "jot", "K": "ka", "L": "el", "M": "em", "N": "en", "O": "o", "P": "pe"},
    **{"Q": "ku", "R": "er", "S": "es", "T": "te", "U": "u", "V": "vau", "W": "we", "X": "iks"},
    **{"Y": "üpsilon", "Z": "zet"},
}
_ABBREVIATION = re.compile(r"([A-ZÄÖÜ]{2,5})s?\b")
# Letters that are easily confused get the same sign; vowels are left out.
_SOUNDS = (
    ("sch|c(?=[eiyäö])|[szßx]", "8"),
    ("[cgkq]", "4"),
    ("[dt]", "2"),
    ("[bp]", "1"),
    ("[fvw]", "3"),
    ("[mn]", "6"),
)


@dataclass(frozen=True)
class Heard:
    """`called` without a `command`: the user was understood so far, but has not finished."""

    called: bool
    command: str = ""
    is_name_alone: bool = False


def _sounds(text: str) -> str:
    text = text.lower()
    for letters, sign in _SOUNDS:
        text = re.sub(letters, sign, text)
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[^\dlr]", "", text))


def _spoken(name: str) -> str:
    return " ".join(_LETTERS.get(c, c) for c in name) if name.isupper() else name


def _as_heard(letters: str) -> str:
    return letters.replace("Z", "C")  # both are pronounced "ze" by many


def _wrong_letters(letters: str, name: str) -> int:
    """One letter too many is allowed: "Hi CGD" may be written as "HCGD"."""
    heard, name = _as_heard(letters), _as_heard(name)
    shorter = [heard[:i] + heard[i + 1 :] for i in range(len(heard))]
    fitting = [text for text in (heard, *shorter) if len(text) == len(name)]
    return min((sum(a != b for a, b in zip(t, name, strict=True)) for t in fitting), default=99)


def command_after_name(text: str, name: str) -> str | None:
    """What follows the name, or None if the text does not begin with a greeting and the name.

    The greeting may be missing if the name itself was recognised clearly.
    """
    greeting = re.match(rf"\W*{GREETING}\b\W*", text, re.IGNORECASE)
    rest = text[greeting.end() :] if greeting else text.lstrip(' ,.;:!?-–„"')
    if exact := re.match(rf"{r'\W?'.join(map(re.escape, name))}\b", rest, re.IGNORECASE):
        return rest[exact.end() :].lstrip(" ,.;:!?-–")
    wanted = _sounds(_spoken(name))
    letters = _ABBREVIATION.match(rest)
    if letters and _wrong_letters(letters[1], name) == 0:
        return rest[letters.end() :].lstrip(" ,.;:!?-–")
    # Recognised as similar words, such as "Zegede" or "zeige dir". Only up to the first comma.
    if not greeting or re.match(r"(?:sie|so|es|das)\b", rest, re.IGNORECASE):
        return None  # an ordinary sentence, such as "Hallo, sie geht da vorne"
    words = list(re.finditer(r"[^\s,.;:!?]+", re.split(r"[,;:!?]|\.\s", rest)[0]))
    for word in words[:3]:
        if _sounds(rest[: word.end()]) in (wanted, f"{wanted}r"):
            return rest[word.end() :].lstrip(" ,.;:!?-–")
    return None


def _without_repetition(text: str, name: str) -> str | None:
    """Like `command_after_name`; "Hey CGD, hallo CGD" is only the name."""
    command = command_after_name(text, name)
    while command and (rest := command_after_name(command, name)) is not None:
        command = rest
    return command


def begins_with_other_abbreviation(text: str, name: str) -> bool:
    """Such as "CDU" or "CDs", but not "CGB" or "HCGT", which could still be the name."""
    greeting = re.match(rf"\W*{GREETING}\b\W*", text, re.IGNORECASE)
    letters = _ABBREVIATION.match(text[greeting.end() :] if greeting else text.lstrip(' „"'))
    return letters is not None and _wrong_letters(letters[1], name) > 1


class NameListener:
    """One for each open microphone. `hear` blocks and raises `SpeechError`."""

    def __init__(
        self,
        speech: SpeechRecognizer,
        name: str,
        question_pause_s: float = 2,
        find: Callable[[np.ndarray, float], list[tuple[int, int]]] = speech_parts,
    ):
        self._speech = speech
        self._name = name
        self._find = find
        self._question_pause = int(question_pause_s * SAMPLE_RATE)
        self._waiting = bytearray()
        self._forget_call()

    def reset(self) -> None:
        self._waiting.clear()
        self._forget_call()

    def _forget_call(self) -> None:
        self._time_left = 0  # samples of silence until the question is over; 0: not called
        self._question: list[str] = []
        self._question_length = 0

    def hear(self, recording: bytes) -> Heard | None:
        """The next piece, as mono, 16 kHz, 16 bits. None as long as nothing has changed."""
        self._waiting += recording
        length = len(self._waiting) // 2
        audio = np.frombuffer(bytes(self._waiting[: length * 2]), "<i2").astype(np.float32) / 32768
        parts = self._find(audio, PAUSE_SECONDS)
        if not parts:
            del self._waiting[: max(0, length - int(KEPT_SECONDS * SAMPLE_RATE)) * 2]
            return self._pass_silence(len(recording) // 2)
        start, end = parts[0]
        is_over = length - end >= PAUSE_SECONDS * SAMPLE_RATE
        if not is_over and length - start < MAX_PHRASE_SECONDS * SAMPLE_RATE:
            return None
        phrase = bytes(self._waiting[start * 2 : end * 2])
        del self._waiting[: end * 2]
        return self._understand(phrase, length - end)

    def _pass_silence(self, samples: int) -> Heard | None:
        if not self._time_left:
            return None
        self._time_left = max(0, self._time_left - samples)
        return None if self._time_left else self._finish()

    def _finish(self) -> Heard:
        question = " ".join(self._question)
        self._forget_call()
        return Heard(bool(question), question[:1].upper() + question[1:])

    def _understand(self, phrase: bytes, silence: int) -> Heard | None:
        """`silence` is how many samples have followed the phrase already."""
        text = self._speech.transcribe(phrase) if self._time_left else self._called(phrase)
        if text is None or (self._time_left and not text):
            return None
        if not text:
            self._time_left = COMMAND_SECONDS * SAMPLE_RATE
            return Heard(called=True, is_name_alone=True)
        self._question.append(text)
        self._question_length += len(phrase) // 2
        self._time_left = max(0, self._question_pause - silence - int(SPEECH_PAD * SAMPLE_RATE))
        if not self._time_left or self._question_length > MAX_QUESTION_SECONDS * SAMPLE_RATE:
            return self._finish()
        return Heard(called=True)

    def _called(self, phrase: bytes) -> str | None:
        plain = self._speech.transcribe(phrase)
        command = _without_repetition(plain, self._name)
        if command is not None or begins_with_other_abbreviation(plain, self._name):
            return command
        for hint in HINTS:
            text = self._speech.transcribe(phrase, hint=hint.format(self._name))
            command = _without_repetition(text, self._name)
            # Now and then, Whisper only repeats the hint, although something else was said.
            if command or (command == "" and len(plain.split()) <= MAX_NAME_WORDS):
                return command
        return None
